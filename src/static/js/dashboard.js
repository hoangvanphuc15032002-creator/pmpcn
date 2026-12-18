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
                ? `${breakdownItems.length} Đầu ghi · ${cameraOnlyCount} chỉ Cam`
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
    storagePageSize: 8,
    camLogsPage: 1,
    camLogsPageSize: 10,
    camLogsTotal: 0,
    camLogsTotalPages: 1,
    burnPage: 1,
    burnPageSize: 10,
    lastBurnRates: [],
};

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
    const grid = document.getElementById('dashboardNvrStorageGrid');
    if (!grid) return;

    if (!items || items.length === 0) {
        grid.innerHTML = `
            <div class="w-full py-12 text-center ink-muted text-sm">
                <i class="ph ph-hard-drives text-3xl mb-2 block opacity-60"></i>
                Chưa có thiết bị NVR nào được đăng ký trong hệ thống.
            </div>
        `;
        AppState._nvrStorageGridIds = '';
        renderPaginationBar('dashNvrStoragePaginationBar', { total: 0 });
        return;
    }

    if (!AppState.charts.nvrStorage) {
        AppState.charts.nvrStorage = {};
    }
    if (!AppState._dashCamChannelMap) {
        AppState._dashCamChannelMap = {};
    }

    const totalItems = items.length;
    const totalPages = Math.max(1, Math.ceil(totalItems / DashPagination.storagePageSize));
    if (DashPagination.storagePage > totalPages) DashPagination.storagePage = totalPages;
    const startIdx = (DashPagination.storagePage - 1) * DashPagination.storagePageSize;
    const pagedItems = items.slice(startIdx, startIdx + DashPagination.storagePageSize);

    const isDark = document.documentElement.classList.contains('dark');

    const currentIds = pagedItems
        .map(i => `${i.nvr_id || i.id}:${i.check_storage === false ? 0 : 1}`)
        .join(',');

    if (AppState._nvrStorageGridIds !== currentIds) {
        Object.values(AppState.charts.nvrStorage).forEach(ch => {
            if (ch && typeof ch.destroy === 'function') ch.destroy();
        });
        AppState.charts.nvrStorage = {};
        AppState._nvrStorageGridIds = currentIds;

        grid.innerHTML = pagedItems.map(item => {
            const nvrId = item.nvr_id || item.id;
            const nvrName = item.nvr_name || item.name || 'NVR';
            const ip = item.ip || '';
            const port = item.port || 80;
            const location = item.location || '';
            const checkStorageEnabled = item.check_storage !== false;

            const middleCockpitHtml = checkStorageEnabled
                ? `
                    <!-- 2. Storage Cockpit Row (Side-by-Side Donut + Clean Telemetry) -->
                    <div class="flex items-center gap-3" id="nvrChartWrapper_${nvrId}">
                        <div class="relative w-[96px] h-[96px] flex-shrink-0 flex items-center justify-center">
                            <canvas id="chartStorageNvr_${nvrId}"></canvas>
                            <div class="absolute inset-0 flex flex-col items-center justify-center pointer-events-none px-1 text-center">
                                <span id="nvrPctLabel_${nvrId}" class="text-[10px] ink-muted font-medium leading-none">Trống</span>
                                <span id="nvrPct_${nvrId}" class="text-[15px] font-bold ink-online font-mono leading-none mt-1">--%</span>
                                <span id="nvrCenterTime_${nvrId}" class="text-[10.5px] font-mono font-semibold ink-secondary mt-0.5 leading-none">--</span>
                            </div>
                        </div>

                        <div class="flex-1 min-w-0 space-y-1.5">
                            <div id="nvrFreeBox_${nvrId}" class="flex items-center justify-between gap-1.5 px-2.5 py-1 rounded text-xs status-box-online">
                                <span id="nvrFreeLabel_${nvrId}" class="font-medium truncate">Trống:</span>
                                <span class="font-mono whitespace-nowrap">
                                    <strong id="nvrFree_${nvrId}" class="font-bold text-[13px]">--G</strong>
                                    <span class="opacity-75 text-[11px]">/<span id="nvrTot_${nvrId}">--G</span></span>
                                </span>
                            </div>

                            <div class="grid grid-cols-2 gap-1.5">
                                <div class="surface-subtle px-2 py-1 flex flex-col justify-between min-w-0">
                                    <span class="text-[11px] ink-muted truncate">Tiêu hao</span>
                                    <span id="nvrBurnRate_${nvrId}" class="font-mono text-xs font-bold ink-primary truncate">-- GB/h</span>
                                </div>
                                <div id="nvrTimeBox_${nvrId}" class="status-box-online rounded-md px-2 py-1 flex flex-col justify-between min-w-0">
                                    <span id="nvrTimeLabel_${nvrId}" class="text-[11px] font-medium truncate">Còn ghi</span>
                                    <div id="nvrTimeRem_${nvrId}" class="font-mono text-xs font-bold leading-tight truncate">--</div>
                                </div>
                            </div>

                            <div id="nvrRunway_${nvrId}" class="text-[11.5px] font-medium px-2 py-0.5 rounded status-box-neutral flex items-center justify-between gap-1 truncate">
                                <span class="truncate">Đang tính ca trực...</span>
                            </div>
                        </div>
                    </div>
                `
                : `
                    <!-- 2. Camera-Only Mode Cockpit (Matches 96px Donut Row Height for Balanced Wallboard Grid) -->
                    <div class="flex items-center gap-3 min-h-[96px]" id="nvrChartWrapper_${nvrId}">
                        <div id="nvrCamOnlyRing_${nvrId}"
                            class="w-[96px] h-[96px] flex-shrink-0 rounded-full flex flex-col items-center justify-center text-center px-2"
                            style="border: 5px solid rgba(56, 189, 248, 0.42); background-color: var(--bg-subtle);">
                            <i class="ph ph-video-camera text-lg ink-brand leading-none"></i>
                            <span id="nvrCamOnlyRatio_${nvrId}" class="text-[14px] font-bold font-mono ink-primary leading-tight mt-1">--/--</span>
                            <span class="text-[10px] font-medium ink-muted leading-none mt-0.5">Camera</span>
                        </div>

                        <div class="flex-1 min-w-0 space-y-1.5">
                            <div class="flex items-center justify-between gap-1.5 px-2.5 py-1 rounded text-xs status-box-info">
                                <span class="font-medium truncate">Chế độ giám sát:</span>
                                <strong class="font-semibold whitespace-nowrap">Chỉ Camera</strong>
                            </div>
                            <div class="surface-subtle px-2.5 py-1.5 rounded text-xs flex items-center justify-between gap-2">
                                <span class="ink-muted truncate">Dung lượng HDD</span>
                                <span class="font-medium ink-secondary whitespace-nowrap">Xoay vòng · Bỏ qua</span>
                            </div>
                            <div class="text-[11.5px] font-medium px-2 py-0.5 rounded surface-subtle ink-secondary flex items-center justify-between gap-1 truncate">
                                <span class="truncate"><i class="ph ph-shield-check ink-brand mr-1"></i>Không kiểm tra ổ cứng</span>
                                <span class="font-mono text-[11px] ink-muted flex-shrink-0">Bỏ qua</span>
                            </div>
                        </div>
                    </div>
                `;

            const footerLeftHtml = checkStorageEnabled
                ? `<span class="ink-muted font-mono truncate">Đã dùng: <span id="nvrUsed_${nvrId}" class="ink-secondary">--G</span></span>`
                : `<span class="ink-muted truncate">Chỉ giám sát Camera</span>`;

            return `
                <article id="cardNvrStorage_${nvrId}" class="nvr-storage-card surface-panel p-3.5 flex flex-col justify-between gap-2.5">
                    <!-- 1. Card Header: NVR Name, Status & Quick Camera Chip -->
                    <div class="flex items-start justify-between gap-2 pb-2 border-b" style="border-color: var(--border-default);">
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

                    ${middleCockpitHtml}

                    <!-- 3. Camera Live Status Section (Summary + Micro 32-Ch LED Bar + Status Line) -->
                    <div class="pt-2 border-t space-y-1.5" style="border-color: var(--border-default);">
                        <div class="flex items-center justify-between gap-2 text-xs">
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

                        <div id="nvrCamFaults_${nvrId}" class="text-xs px-2.5 py-1 rounded status-box-neutral flex items-center justify-between gap-1.5 min-h-[26px] overflow-hidden">
                            <span class="truncate">Đang đồng bộ kênh camera...</span>
                        </div>
                    </div>

                    <!-- 4. Clean Card Footer -->
                    <div class="pt-1.5 border-t flex items-center justify-between gap-2 text-xs" style="border-color: var(--border-default);">
                        ${footerLeftHtml}
                        <div class="flex items-center gap-3 flex-shrink-0">
                            <button type="button" onclick="exitStorageFullscreenIfActive(); openCameraMonitorForNvr(${nvrId}, 'configured')" class="ink-secondary hover:ink-primary hover:underline font-medium transition">
                                Camera
                            </button>
                            <button type="button" onclick="exitStorageFullscreenIfActive(); switchTab('nvrs')" class="ink-brand hover:underline font-semibold inline-flex items-center gap-0.5 transition">
                                <span>${checkStorageEnabled ? 'Ổ cứng' : 'Cấu hình'}</span>
                                <i class="ph ph-arrow-right text-xs"></i>
                            </button>
                        </div>
                    </div>
                </article>
            `;
        }).join('');
    }

    // Update all values and charts silently in-place
    pagedItems.forEach((item, idx) => {
        const nvrId = item.nvr_id || item.id;
        const globalIdx = startIdx + idx;
        const status = (item.status || 'OFFLINE').toUpperCase();
        const isOnline = status === 'ONLINE';
        const checkStorageEnabled = item.check_storage !== false;
        const storageErr = checkStorageEnabled
            ? (item.storage_error || (
                Array.isArray(item.drives) ? (item.drives.find(d => d && d.permission_denied)?.error_message || null) : null
            ))
            : null;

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

        // 1. NVR status badge (subtle neutral pill when Online to avoid green overload)
        const badgeEl = document.getElementById(`nvrBadge_${nvrId}`);
        if (badgeEl) {
            let statusBadge = '<span class="badge badge-offline text-[11px] py-0.5 px-1.5">Offline</span>';
            if (storageErr) {
                statusBadge = `<span class="badge badge-warning text-[11px] py-0.5 px-1.5" title="${escapeHtml(storageErr)}">HTTP 403</span>`;
            } else if (isOnline) {
                statusBadge = '<span class="badge badge-neutral text-[11px] py-0.5 px-1.5"><span class="status-dot online" style="width:6px;height:6px;"></span>Online</span>';
            } else if (status === 'WARNING') {
                statusBadge = '<span class="badge badge-warning text-[11px] py-0.5 px-1.5">Cảnh báo</span>';
            }
            if (!checkStorageEnabled) {
                statusBadge += ' <span class="badge badge-info text-[10.5px] py-0.5 px-1.5" title="Đầu ghi chỉ giám sát Camera (đã tắt kiểm tra ổ cứng)">Chỉ Cam</span>';
            }
            badgeEl.innerHTML = statusBadge;
        }

        // 2. Storage metrics (only for NVRs with check_storage enabled)
        const colorDotEl = document.getElementById(`nvrColorDot_${nvrId}`);
        const chartTheme = _getNvrChartTheme(freePct, Boolean(storageErr), isDark);
        if (checkStorageEnabled) {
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
                    freeBoxEl.className = 'flex items-center justify-between gap-1.5 px-2.5 py-1 rounded text-xs';
                    freeBoxEl.style.backgroundColor = chartTheme.boxBg;
                    freeBoxEl.style.border = `1px solid ${chartTheme.boxBorder}`;
                    freeBoxEl.style.color = chartTheme.ink;
                }
                if (freeLabelEl) freeLabelEl.textContent = 'HDD bị khóa:';
                if (usedEl) usedEl.innerHTML = '<span class="ink-warning">Thiếu quyền Store Mgmt</span>';
                if (pctLabelEl) pctLabelEl.textContent = 'Quyền';
                if (pctEl) {
                    pctEl.textContent = '403';
                    pctEl.className = 'text-[15px] font-bold font-mono leading-none mt-1';
                    pctEl.style.color = chartTheme.ink;
                }
                if (centerTimeEl) {
                    centerTimeEl.textContent = 'Khóa HDD';
                    centerTimeEl.className = 'text-[10.5px] font-mono font-semibold ink-warning mt-0.5 leading-none';
                }
                if (burnRateEl) burnRateEl.textContent = '-- GB/h';
                if (timeBoxEl) timeBoxEl.className = 'status-box-warning rounded-md px-2 py-1 flex flex-col justify-between min-w-0';
                if (timeRemEl) timeRemEl.textContent = 'Thiếu quyền';
                if (runwayEl) {
                    runwayEl.className = 'text-[11.5px] font-medium px-2 py-0.5 rounded status-box-warning flex items-center justify-between gap-1 truncate';
                    runwayEl.innerHTML = '<span class="truncate"><i class="ph ph-lock mr-1"></i>Bật quyền Store Management</span>';
                }
            } else {
                if (totEl) totEl.textContent = `${totalG}G`;
                if (freeEl) freeEl.textContent = `${freeG}G`;
                if (freeBoxEl) {
                    freeBoxEl.className = 'flex items-center justify-between gap-1.5 px-2.5 py-1 rounded text-xs';
                    freeBoxEl.style.backgroundColor = chartTheme.boxBg;
                    freeBoxEl.style.border = `1px solid ${chartTheme.boxBorder}`;
                    freeBoxEl.style.color = chartTheme.ink;
                }
                if (freeLabelEl) freeLabelEl.textContent = 'Trống:';
                if (usedEl) usedEl.textContent = `${usedG}G (${usedPct}%)`;
                if (pctLabelEl) pctLabelEl.textContent = 'Trống';
                if (pctEl) {
                    pctEl.textContent = `${freePct}%`;
                    pctEl.className = 'text-[15px] font-bold font-mono leading-none mt-1';
                    pctEl.style.color = chartTheme.ink;
                }

                if (!hasDiskData) {
                    if (centerTimeEl) {
                        centerTimeEl.textContent = 'Chưa có ổ';
                        centerTimeEl.className = 'text-[10.5px] font-mono ink-muted mt-0.5 leading-none';
                    }
                    if (burnRateEl) burnRateEl.textContent = '-- GB/h';
                    if (timeBoxEl) timeBoxEl.className = 'status-box-neutral rounded-md px-2 py-1 flex flex-col justify-between min-w-0';
                    if (timeRemEl) timeRemEl.textContent = '--';
                    if (runwayEl) {
                        runwayEl.className = 'text-[11.5px] font-medium px-2 py-0.5 rounded status-box-neutral flex items-center justify-between gap-1 truncate';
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
                        centerTimeEl.className = `text-[10.5px] font-mono font-semibold mt-0.5 leading-none ${centerInk}`;
                    }
                    if (timeBoxEl) timeBoxEl.className = `${timeCls} rounded-md px-2 py-1 flex flex-col justify-between min-w-0`;
                    if (timeLabelEl) timeLabelEl.className = `text-[11px] font-medium truncate ${hoursRem >= 48 ? 'ink-muted' : ''}`;
                    if (timeRemEl) timeRemEl.innerHTML = timeHtml;
                    if (runwayEl) {
                        runwayEl.className = `text-[11.5px] font-medium px-2 py-0.5 rounded ${runwayCls} flex items-center justify-between gap-1 truncate`;
                        runwayEl.innerHTML = runwayHtml;
                    }
                }
            }
        }

        // 3. Per-NVR Camera Status, Micro 32-Ch LED Bar & Status Line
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
        }

        const camHeaderChip = document.getElementById(`nvrCamHeaderChip_${nvrId}`);
        const camHeaderChipText = document.getElementById(`nvrCamHeaderChipText_${nvrId}`);
        if (camHeaderChip && camHeaderChipText) {
            if (camsOffline > 0) {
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
                camHeaderChip.className = 'badge badge-info cursor-pointer flex-shrink-0 font-mono text-[11px] py-0.5 px-2';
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

        const camStatText = document.getElementById(`nvrCamStatText_${nvrId}`);
        if (camStatText) {
            if (camsConfigured === 0) {
                camStatText.innerHTML = '<span class="ink-muted">Chưa có kênh</span>';
            } else if (camsOffline > 0) {
                camStatText.innerHTML = `<span class="ink-brand font-bold">${camsOnline}</span>/<span class="ink-primary">${camsConfigured}</span> <span class="ink-error font-bold">(${camsOffline} mất hình)</span>`;
            } else if (camsWarning > 0) {
                camStatText.innerHTML = `<span class="ink-brand font-bold">${camsOnline}</span>/<span class="ink-primary">${camsConfigured}</span> <span class="ink-warning font-bold">(${camsWarning} cảnh báo)</span>`;
            } else {
                camStatText.innerHTML = `<span class="ink-brand font-semibold">${camsOnline}/${camsConfigured} Online</span>`;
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
            if (offlineList.length > 0) {
                const isOnlyWarn = camsOffline === 0 && camsWarning > 0;
                faultsEl.className = `${isOnlyWarn ? 'status-box-warning' : 'status-box-error'} text-xs font-mono px-2.5 py-1 rounded flex items-center justify-between gap-1.5 min-h-[26px] overflow-hidden cursor-pointer`;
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
                faultsEl.className = 'surface-subtle ink-secondary text-xs font-medium px-2.5 py-1 rounded flex items-center justify-between gap-1.5 min-h-[26px] overflow-hidden';
                faultsEl.onclick = null;
                faultsEl.innerHTML = `<span class="truncate"><i class="ph ph-check-circle ink-brand mr-1"></i>Tất cả ${camsConfigured} camera ổn định</span><span class="font-mono font-semibold ink-brand flex-shrink-0">100%</span>`;
            } else {
                faultsEl.className = 'status-box-neutral text-xs px-2.5 py-1 rounded flex items-center justify-between gap-1.5 min-h-[26px] overflow-hidden';
                faultsEl.onclick = null;
                faultsEl.innerHTML = '<span class="truncate">Chưa đồng bộ camera · Bấm Quét Camera</span>';
            }
        }

        if (!checkStorageEnabled) {
            const camOnlyRatioEl = document.getElementById(`nvrCamOnlyRatio_${nvrId}`);
            const camOnlyRingEl = document.getElementById(`nvrCamOnlyRing_${nvrId}`);
            if (camOnlyRatioEl) {
                camOnlyRatioEl.textContent = camsConfigured > 0 ? `${camsOnline}/${camsConfigured}` : '0 Cam';
            }
            const ringAccent = camsOffline > 0
                ? '#fb7185'
                : (camsWarning > 0 ? '#fb923c' : '#38bdf8');
            if (colorDotEl) {
                colorDotEl.style.backgroundColor = ringAccent;
            }
            if (camOnlyRingEl) {
                camOnlyRingEl.style.borderColor = camsOffline > 0
                    ? 'rgba(251, 113, 133, 0.72)'
                    : (camsWarning > 0 ? 'rgba(251, 146, 60, 0.65)' : 'rgba(56, 189, 248, 0.45)');
            }
        }

        // 4. Update Chart instance silently in-place (only for storage-monitored NVRs)
        const freeGNum = storageErr ? 0 : parseFloat(freeG);
        const usedGNum = storageErr ? 1 : parseFloat(usedG);
        const freeColor = chartTheme.ring;
        const freeHoverColor = chartTheme.hover;
        const trackColor = chartTheme.track;
        const trackHoverColor = chartTheme.trackHover;
        const arcSpacing = (freeGNum > 0 && usedGNum > 0) ? 2 : 0;
        const canvas = checkStorageEnabled ? document.getElementById(`chartStorageNvr_${nvrId}`) : null;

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
                        animation: { duration: 450 },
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

    const pagEl = document.getElementById('dashNvrStoragePaginationBar');
    if (pagEl) {
        pagEl.classList.toggle('wallboard-single-page', totalPages <= 1);
    }

    renderPaginationBar('dashNvrStoragePaginationBar', {
        page: DashPagination.storagePage,
        pageSize: DashPagination.storagePageSize,
        total: totalItems,
        totalPages,
        itemLabel: 'đầu ghi NVR',
        pageSizeOptions: [8, 12, 24, 48],
        onPageChange: (nextPage) => {
            DashPagination.storagePage = nextPage;
            renderDashboardNvrStorage(items);
        },
        onPageSizeChange: (nextSize) => {
            DashPagination.storagePageSize = nextSize;
            DashPagination.storagePage = 1;
            renderDashboardNvrStorage(items);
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
