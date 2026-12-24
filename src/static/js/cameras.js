/**
 * Enterprise NVR Management System - 32-Channel Visual Camera Matrix Module
 */

const CameraState = {
    currentNvrId: null,
    currentNvrName: '',
    matrixData: null,
    activeFilter: 'ALL',
    searchQuery: '',
    logsPage: 1,
    logsPageSize: 10,
    logsTotal: 0,
    logsTotalPages: 1,
    activeSnapshot: {
        nvrId: null,
        channelNo: null,
        name: '',
        ip: '',
        model: ''
    }
};

/**
 * Open 32-Channel Matrix Modal for a specific NVR
 */
async function openCameraMatrixModal(nvrId = null) {
    const modal = document.getElementById('modalCameraMatrix');
    if (!modal) return;

    modal.classList.remove('hidden');
    modal.style.display = 'flex';
    document.body.style.overflow = 'hidden';

    // Populate NVR select options
    await populateMatrixNvrSelect(nvrId);

    // If no nvrId provided, pick the first one
    const selectElem = document.getElementById('matrixNvrSelect');
    const targetNvrId = nvrId || (selectElem && selectElem.value ? parseInt(selectElem.value) : null);

    // Default to 'LOGS' mode (Camera Offline Events from NVR) as requested
    switchMatrixViewMode('LOGS');

    if (targetNvrId) {
        await loadCameraMatrix(targetNvrId);
    }
}

/**
 * Close Matrix Modal
 */
function closeCameraMatrixModal() {
    const modal = document.getElementById('modalCameraMatrix');
    if (modal) {
        modal.classList.add('hidden');
        modal.style.display = 'none';
    }
    document.body.style.overflow = '';
}

/**
 * Populate NVR Dropdown from AppState or API
 */
async function populateMatrixNvrSelect(selectedNvrId = null) {
    const selectElem = document.getElementById('matrixNvrSelect');
    if (!selectElem) return;

    try {
        let nvrs = AppState.nvrsList || AppState.nvrs || [];
        if (nvrs.length === 0) {
            const data = await apiRequest('/nvrs?limit=100');
            nvrs = data.items || [];
            AppState.nvrsList = nvrs;
        }

        selectElem.innerHTML = nvrs.map(n => 
            `<option value="${n.id}" ${selectedNvrId && n.id === selectedNvrId ? 'selected' : ''}>${escapeHtml(n.name)} (${escapeHtml(n.ip)})</option>`
        ).join('');
    } catch (err) {
        console.error('Failed to populate NVR select:', err);
    }
}

/**
 * Handle NVR Select Change in Modal
 */
async function onMatrixNvrChange(nvrId) {
    if (!nvrId) return;
    await loadCameraMatrix(parseInt(nvrId));
}

/**
 * Load 32-Channel Matrix Data from API
 */
async function loadCameraMatrix(nvrId) {
    CameraState.currentNvrId = nvrId;
    CameraState.logsPage = 1;
    const grid = document.getElementById('matrixGrid');
    if (grid) {
        grid.innerHTML = `
            <div class="col-span-full py-12 text-center text-slate-400">
                <i class="ph ph-spinner-gap animate-spin text-2xl ink-brand mb-2 block"></i>
                <p class="text-xs">Đang nạp dữ liệu ma trận 32 kênh camera...</p>
            </div>
        `;
    }

    try {
        const data = await apiRequest(`/nvrs/${nvrId}/cameras`);
        CameraState.matrixData = data;
        CameraState.currentNvrName = data.nvr_name;

        // Update Header Badge & KPIs
        renderMatrixSummary(data);

        // Update active view mode
        if (CameraState.viewMode === 'GRID') {
            renderMatrixGrid();
        } else {
            loadNvrOfflineLogs(nvrId);
        }
    } catch (err) {
        if (grid) {
            grid.innerHTML = `
                <div class="col-span-full py-8 text-center text-rose-400">
                    <i class="ph ph-warning-circle text-2xl mb-2 block"></i>
                    <p class="text-xs font-semibold">Không thể nạp ma trận camera: ${escapeHtml(err.message)}</p>
                </div>
            `;
        }
    }
}

/**
 * Switch Matrix Modal View Mode: 'LOGS' (Default) vs 'GRID'
 */
function switchMatrixViewMode(mode = 'LOGS') {
    CameraState.viewMode = mode;
    const btnLogs = document.getElementById('tabBtnOfflineLogs');
    const btnGrid = document.getElementById('tabBtnGridMatrix');
    const viewLogs = document.getElementById('matrixOfflineLogsView');
    const viewGrid = document.getElementById('matrixGridViewContainer');

    if (mode === 'LOGS') {
        if (btnLogs) btnLogs.className = 'btn btn-danger btn-sm';
        if (btnGrid) btnGrid.className = 'btn btn-secondary btn-sm';
        if (viewLogs) viewLogs.classList.remove('hidden');
        if (viewGrid) viewGrid.classList.add('hidden');
        if (CameraState.currentNvrId) {
            loadNvrOfflineLogs(CameraState.currentNvrId);
        }
    } else {
        if (btnLogs) btnLogs.className = 'btn btn-secondary btn-sm';
        if (btnGrid) btnGrid.className = 'btn btn-primary btn-sm';
        if (viewLogs) viewLogs.classList.add('hidden');
        if (viewGrid) viewGrid.classList.remove('hidden');
        renderMatrixGrid();
    }
}

/**
 * Load Offline Camera Events specifically pushed from this NVR
 */
async function loadNvrOfflineLogs(nvrId, resetPage = false) {
    const tbody = document.getElementById('matrixOfflineLogsTbody');
    if (!tbody || !nvrId) return;
    if (resetPage) CameraState.logsPage = 1;

    try {
        const url = `/dashboard/camera-offline-logs/paged?nvr_id=${nvrId}&page=${CameraState.logsPage}&page_size=${CameraState.logsPageSize}`;
        const data = await apiRequest(url);
        const logs = Array.isArray(data) ? data : (data.items || []);
        CameraState.logsPage = data.page || 1;
        CameraState.logsPageSize = data.page_size || CameraState.logsPageSize;
        CameraState.logsTotal = data.total ?? logs.length;
        CameraState.logsTotalPages = data.total_pages || 1;

        renderNvrOfflineLogsTable(logs);
        renderPaginationBar('matrixOfflineLogsPaginationBar', {
            page: CameraState.logsPage,
            pageSize: CameraState.logsPageSize,
            total: CameraState.logsTotal,
            totalPages: CameraState.logsTotalPages,
            itemLabel: 'sự kiện camera',
            pageSizeOptions: [10, 20, 50],
            onPageChange: (nextPage) => {
                CameraState.logsPage = nextPage;
                loadNvrOfflineLogs(nvrId, false);
            },
            onPageSizeChange: (nextSize) => {
                CameraState.logsPageSize = nextSize;
                CameraState.logsPage = 1;
                loadNvrOfflineLogs(nvrId, false);
            },
        });

        // Update badge counters
        const badge = document.getElementById('tabOfflineCountBadge');
        const label = document.getElementById('logsOfflineCountLabel');
        const activeCount = CameraState.matrixData ? CameraState.matrixData.offline_count : logs.filter(l => l.is_loss).length;
        if (badge) badge.textContent = activeCount;
        if (label) label.textContent = `${activeCount} Camera đang mất tín hiệu`;
    } catch (err) {
        console.error('Failed to load NVR offline logs:', err);
        renderPaginationBar('matrixOfflineLogsPaginationBar', { total: 0 });
        tbody.innerHTML = `
            <tr>
                <td colspan="7" class="py-6 text-center text-rose-400 text-xs">
                    Lỗi tải nhật ký: ${escapeHtml(err.message)}
                </td>
            </tr>
        `;
    }
}

/**
 * Render NVR Offline Logs Table
 */
function renderNvrOfflineLogsTable(logs) {
    const tbody = document.getElementById('matrixOfflineLogsTbody');
    if (!tbody) return;

    if (!logs || logs.length === 0) {
        tbody.innerHTML = `
            <tr>
                <td colspan="7" class="py-12 text-center text-slate-500 text-xs">
                    <i class="ph ph-check-circle ink-online text-2xl mb-2 block"></i>
                    <p class="font-bold text-slate-300">Không có camera nào mất tín hiệu trên đầu ghi này!</p>
                    <p class="text-slate-500 mt-1">Đầu ghi chưa ghi nhận sự kiện VideoLoss nào.</p>
                </td>
            </tr>
        `;
        return;
    }

    tbody.innerHTML = logs.map(item => {
        const statusBadge = item.is_loss
            ? `<span class="badge badge-offline"><span class="status-dot offline"></span>Mất tín hiệu</span>`
            : `<span class="badge badge-online"><i class="ph ph-check-circle text-sm"></i>Đã khôi phục</span>`;

        const checkBtn = item.channel_no && item.nvr_id
            ? `<button type="button" data-nvr-id="${item.nvr_id}" data-ch-no="${item.channel_no}" data-cam-name="${escapeHtml(item.camera_name || '')}" data-nvr-ip="${escapeHtml(item.nvr_ip || '')}" onclick="openSnapshotModal(Number(this.dataset.nvrId), Number(this.dataset.chNo), this.dataset.camName, this.dataset.nvrIp)" class="btn btn-secondary btn-sm" title="Xem ảnh chụp trực tiếp từ đầu ghi">
                <i class="ph ph-camera text-base ink-brand"></i><span>Xem ảnh</span>
            </button>`
            : '<span class="ink-muted">—</span>';

        return `
            <tr class="${item.is_loss ? 'row-fault' : ''}">
                <td class="font-mono font-bold ink-brand whitespace-nowrap">Kênh ${item.channel_no || '??'}</td>
                <td class="font-semibold ink-primary">${escapeHtml(item.camera_name || 'Camera')}</td>
                <td class="font-mono text-[13px] ink-secondary">${escapeHtml(item.details?.ip || item.nvr_ip || '--')}</td>
                <td>${statusBadge}</td>
                <td class="font-mono text-[13px] ink-secondary whitespace-nowrap">${formatDate(item.created_at)}</td>
                <td>
                    <span class="badge badge-neutral font-mono">
                        <i class="ph ph-lightning ink-brand text-xs"></i>
                        <span>${escapeHtml(item.source || 'eventManager.cgi')}</span>
                    </span>
                </td>
                <td class="text-right whitespace-nowrap">${checkBtn}</td>
            </tr>
        `;
    }).join('');
}

/**
 * Force Sync Cameras on NVR
 */
async function handleSyncCameras() {
    if (!CameraState.currentNvrId) return;
    const btn = document.getElementById('btnSyncCameras');
    const icon = document.getElementById('syncCamerasIcon');
    if (btn) btn.disabled = true;
    if (icon) icon.classList.add('animate-spin');

    try {
        showToast('Đang quét tín hiệu 32 cổng từ đầu ghi...', 'info');
        const data = await apiRequest(`/nvrs/${CameraState.currentNvrId}/sync-cameras`, { method: 'POST' });
        CameraState.matrixData = data;
        showToast('Đồng bộ ma trận camera thành công!');
        await loadCameraMatrix(CameraState.currentNvrId);
        // Refresh dashboard stats as well
        if (typeof loadDashboardData === 'function') {
            loadDashboardData();
        }
    } catch (err) {
        showToast(`Lỗi quét camera: ${err.message}`, 'error');
    } finally {
        if (btn) btn.disabled = false;
        if (icon) icon.classList.remove('animate-spin');
    }
}

/**
 * Set Filter (ALL, ONLINE, OFFLINE, UNASSIGNED)
 */
function setMatrixFilter(filterType) {
    CameraState.activeFilter = filterType;
    document.querySelectorAll('.matrix-filter-btn').forEach(btn => {
        if (btn.dataset.filter === filterType) {
            btn.className = 'matrix-filter-btn px-2.5 py-1 rounded-md font-medium transition active bg-blue-600/20 text-blue-400 border border-blue-500/30';
        } else {
            btn.className = 'matrix-filter-btn px-2.5 py-1 rounded-md font-medium text-slate-400 hover:text-white transition';
        }
    });
    renderMatrixGrid();
}

/**
 * Filter Matrix Grid by Search Query
 */
function filterMatrixGrid() {
    const input = document.getElementById('matrixSearchInput');
    CameraState.searchQuery = input ? input.value.trim().toLowerCase() : '';
    renderMatrixGrid();
}

/**
 * Render Header Badges and KPI Counters
 */
function renderMatrixSummary(data) {
    if (!data) return;
    const badge = document.getElementById('matrixNvrBadge');
    if (badge && data.nvr_name) {
        badge.textContent = `${data.nvr_name} (${data.ip || ''}:${data.port || ''})`;
    }

    const kpiConfigured = document.getElementById('matrixKpiConfigured');
    if (kpiConfigured) {
        const configuredCount = data.total_configured !== undefined 
            ? data.total_configured 
            : ((data.online_count || 0) + (data.offline_count || 0));
        kpiConfigured.textContent = `${configuredCount}/32`;
    }

    const kpiOnline = document.getElementById('matrixKpiOnline');
    if (kpiOnline) kpiOnline.textContent = `${data.online_count || 0} Kênh`;

    const kpiOffline = document.getElementById('matrixKpiOffline');
    if (kpiOffline) kpiOffline.textContent = `${data.offline_count || 0} Kênh`;

    const kpiUnassigned = document.getElementById('matrixKpiUnassigned');
    if (kpiUnassigned) kpiUnassigned.textContent = `${data.unassigned_count || 0} Kênh`;
}

/**
 * Render 32 Channel Cards into the Visual Matrix Grid
 */
function renderMatrixGrid() {
    const grid = document.getElementById('matrixGrid');
    if (!grid || !CameraState.matrixData) return;

    let channels = CameraState.matrixData.channels || [];

    // Filter by Status
    if (CameraState.activeFilter !== 'ALL') {
        channels = channels.filter(c => c.status === CameraState.activeFilter);
    }

    // Filter by Search Query
    if (CameraState.searchQuery) {
        const q = CameraState.searchQuery;
        channels = channels.filter(c => 
            c.name.toLowerCase().includes(q) ||
            c.ip.toLowerCase().includes(q) ||
            `ch ${c.channel_no}`.includes(q) ||
            `kênh ${c.channel_no}`.includes(q) ||
            (c.device_type && c.device_type.toLowerCase().includes(q))
        );
    }

    if (channels.length === 0) {
        grid.innerHTML = `
            <div class="col-span-full py-8 text-center text-slate-500 text-xs">
                Không tìm thấy kênh camera nào phù hợp bộ lọc.
            </div>
        `;
        return;
    }

    grid.innerHTML = channels.map(c => renderChannelCell(c)).join('');
}

/**
 * Render a single Channel Cell
 */
function renderChannelCell(c) {
    const chFormatted = c.channel_no < 10 ? `CH 0${c.channel_no}` : `CH ${c.channel_no}`;
    
    let borderClass = 'border-slate-800 bg-slate-900/40 opacity-70';
    let statusBadge = '<span class="text-[9px] font-mono text-slate-500">Trống</span>';
    let dotClass = 'bg-slate-600';
    let canPreview = false;

    if (c.status === 'ONLINE') {
        borderClass = 'border-emerald-500/30 bg-emerald-950/20 hover:border-emerald-500/70 shadow-sm shadow-emerald-500/5';
        statusBadge = '<span class="text-[9px] font-mono font-semibold text-emerald-400">Có tín hiệu</span>';
        dotClass = 'bg-emerald-400';
        canPreview = true;
    } else if (c.status === 'OFFLINE') {
        borderClass = 'border-rose-500/60 bg-rose-950/30 hover:border-rose-500 shadow-md shadow-rose-500/10 animate-pulse';
        statusBadge = '<span class="text-[9px] font-mono font-bold text-rose-400">MẤT TÍN HIỆU</span>';
        dotClass = 'bg-rose-500 animate-ping';
        canPreview = false;
    }

    const nameDisplay = c.name ? escapeHtml(c.name) : `Kênh ${c.channel_no}`;
    const ipDisplay = c.ip ? escapeHtml(c.ip) : '--';
    const modelDisplay = c.device_type ? escapeHtml(c.device_type) : (c.status === 'UNASSIGNED' ? 'Chưa gán' : 'Dahua IPC');

    return `
        <div class="rounded-xl border ${borderClass} p-2.5 flex flex-col justify-between transition-all duration-200 group relative">
            <!-- Top Channel No & Dot -->
            <div>
                <div class="flex items-center justify-between mb-1.5">
                    <span class="text-[10px] font-mono font-bold px-1.5 py-0.5 rounded bg-slate-800/80 text-white">${chFormatted}</span>
                    <div class="flex items-center space-x-1">
                        <span class="w-1.5 h-1.5 rounded-full ${dotClass}"></span>
                        ${statusBadge}
                    </div>
                </div>

                <!-- Camera Name -->
                <h5 class="text-xs font-bold text-white leading-snug line-clamp-2 mt-1" title="${nameDisplay}">${nameDisplay}</h5>
            </div>

            <!-- Bottom Specs & Action -->
            <div class="mt-2 pt-2 border-t border-slate-800/50">
                <div class="flex items-center justify-between text-[10px] font-mono text-slate-400">
                    <span class="truncate">${ipDisplay}</span>
                </div>
                <div class="text-[9px] text-slate-500 truncate mt-0.5" title="${modelDisplay}">
                    ${modelDisplay}
                </div>

                ${canPreview ? `
                    <button type="button" data-nvr-id="${c.nvr_id}" data-ch-no="${c.channel_no}" data-cam-name="${escapeHtml(c.name || '')}" data-cam-ip="${escapeHtml(c.ip || '')}" data-cam-model="${escapeHtml(c.device_type || '')}" onclick="openSnapshotModal(Number(this.dataset.nvrId), Number(this.dataset.chNo), this.dataset.camName, this.dataset.camIp, this.dataset.camModel)"
                        class="mt-2 btn btn-secondary btn-sm w-full">
                        <i class="ph ph-camera text-sm ink-brand"></i>
                        <span>Xem ảnh</span>
                    </button>
                ` : (c.status === 'OFFLINE' ? `
                    <div class="mt-2 w-full py-1.5 rounded status-box-error text-xs font-semibold text-center flex items-center justify-center gap-1">
                        <i class="ph ph-warning-circle text-sm"></i>
                        <span>Mất kết nối</span>
                    </div>
                ` : `
                    <div class="mt-2 py-1 text-[10px] text-slate-600 text-center italic">Slot trống</div>
                `)}
            </div>
        </div>
    `;
}

/**
 * Open Snapshot Live Preview Modal
 */
function openSnapshotModal(nvrId, channelNo, name, ip, model) {
    CameraState.activeSnapshot = { nvrId, channelNo, name, ip, model };
    const modal = document.getElementById('modalSnapshotPreview');
    if (!modal) return;

    modal.classList.remove('hidden');
    modal.style.display = 'flex';

    const chBadge = document.getElementById('snapshotModalChannelBadge');
    if (chBadge) chBadge.textContent = channelNo < 10 ? `CH 0${channelNo}` : `CH ${channelNo}`;

    const subtitle = document.getElementById('snapshotModalSubtitle');
    if (subtitle) subtitle.textContent = `Tên: ${name} • IP: ${ip} • Model: ${model || 'Dahua IPC'}`;

    loadSnapshotFrame(nvrId, channelNo);
}

let currentSnapshotObjectUrl = null;

function _revokeSnapshotObjectUrl() {
    if (currentSnapshotObjectUrl) {
        try {
            URL.revokeObjectURL(currentSnapshotObjectUrl);
        } catch (err) {
            // ignore revoke errors
        }
        currentSnapshotObjectUrl = null;
    }
}

/**
 * Load / Refresh Snapshot Frame
 */
function loadSnapshotFrame(nvrId, channelNo) {
    const spinner = document.getElementById('snapshotLoadingSpinner');
    const img = document.getElementById('snapshotImage');
    const errState = document.getElementById('snapshotErrorState');
    const timeLabel = document.getElementById('snapshotTimestamp');

    if (spinner) spinner.classList.remove('hidden');
    if (errState) errState.classList.add('hidden');
    if (img) img.classList.add('hidden');

    const token = localStorage.getItem('nvr_access_token') || '';
    // Append timestamp query param to prevent browser caching
    const url = `/api/v1/nvrs/${nvrId}/channels/${channelNo}/snapshot?t=${Date.now()}`;

    // Fetch via authenticated API request to get image blob
    fetch(url, {
        headers: { 'Authorization': `Bearer ${token}` }
    })
    .then(res => {
        if (res.status === 401) {
            if (typeof handleSessionExpired === 'function') handleSessionExpired();
            throw new Error('Phiên đăng nhập đã hết hạn');
        }
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        return res.blob();
    })
    .then(blob => {
        _revokeSnapshotObjectUrl();
        const objectUrl = URL.createObjectURL(blob);
        currentSnapshotObjectUrl = objectUrl;
        if (img) {
            img.src = objectUrl;
            img.classList.remove('hidden');
        }
        if (spinner) spinner.classList.add('hidden');
        if (timeLabel) timeLabel.textContent = `Khung hình: ${new Date().toLocaleTimeString('vi-VN')}`;
    })
    .catch(err => {
        console.error('Snapshot fetch error:', err);
        if (spinner) spinner.classList.add('hidden');
        if (errState) errState.classList.remove('hidden');
    });
}

function refreshCurrentSnapshot() {
    const { nvrId, channelNo } = CameraState.activeSnapshot;
    if (nvrId && channelNo) {
        loadSnapshotFrame(nvrId, channelNo);
    }
}

function onSnapshotLoaded() {
    const spinner = document.getElementById('snapshotLoadingSpinner');
    if (spinner) spinner.classList.add('hidden');
}

function onSnapshotError() {
    const spinner = document.getElementById('snapshotLoadingSpinner');
    const errState = document.getElementById('snapshotErrorState');
    if (spinner) spinner.classList.add('hidden');
    if (errState) errState.classList.remove('hidden');
}

function closeSnapshotModal() {
    const modal = document.getElementById('modalSnapshotPreview');
    if (modal) {
        modal.classList.add('hidden');
        modal.style.display = 'none';
    }
    const img = document.getElementById('snapshotImage');
    if (img) img.src = '';
    _revokeSnapshotObjectUrl();
}

// =========================================================================
// REAL-TIME EVENT STREAM (SSE) CLIENT FOR DAHUA EVENTMANAGER (AUTHENTICATED)
// =========================================================================
let sseSource = null;
let sseReconnectTimer = null;
let sseConnecting = false;

function closeRealtimeEventStream() {
    if (sseReconnectTimer) {
        clearTimeout(sseReconnectTimer);
        sseReconnectTimer = null;
    }
    if (sseSource) {
        try {
            sseSource.close();
        } catch (err) {
            // ignore close errors
        }
        sseSource = null;
    }
    sseConnecting = false;
    updateStreamBadgeUI(false);
}

async function initRealtimeEventStream() {
    if (sseSource || sseConnecting) return;
    if (!window.AppState || !AppState.token) return;

    sseConnecting = true;
    try {
        const ticketRes = await apiRequest('/events/ticket', { method: 'POST' });
        if (!ticketRes || !ticketRes.ticket || !AppState.token) {
            sseConnecting = false;
            return;
        }

        const streamUrl = `/api/v1/events/stream?ticket=${encodeURIComponent(ticketRes.ticket)}`;
        sseSource = new EventSource(streamUrl);

        sseSource.addEventListener('init', (e) => {
            try {
                const data = JSON.parse(e.data);
                console.log('Realtime Event Stream Initialized:', data);
                updateStreamBadgeUI(true);
            } catch (err) {
                console.error('Error parsing SSE init event:', err);
            }
        });

        sseSource.addEventListener('video_loss_event', (e) => {
            try {
                const ev = JSON.parse(e.data);
                handleIncomingVideoLoss(ev);
            } catch (err) {
                console.error('Error handling video_loss_event:', err);
            }
        });

        sseSource.addEventListener('camera_scan_updated', (e) => {
            try {
                const ev = JSON.parse(e.data);
                if (ev && ev.totals && typeof updateSidebarOfflineCamBadge === 'function') {
                    updateSidebarOfflineCamBadge((ev.totals.offline || 0) + (ev.totals.warning || 0));
                }
                if (AppState.currentTab === 'cameras' && typeof loadCameraMonitorOverview === 'function') {
                    loadCameraMonitorOverview(false);
                } else if (AppState.currentTab === 'dashboard' && typeof loadDashboardData === 'function') {
                    loadDashboardData(false);
                }
            } catch (err) {
                console.error('Error handling camera_scan_updated:', err);
            }
        });

        sseSource.addEventListener('stream_connected', () => {
            updateStreamBadgeUI(true);
        });

        sseSource.onerror = () => {
            // Ticket is single-use: close and reconnect with a fresh authenticated ticket after backoff
            closeRealtimeEventStream();
            if (window.AppState && AppState.token && !sseReconnectTimer) {
                sseReconnectTimer = setTimeout(() => {
                    sseReconnectTimer = null;
                    initRealtimeEventStream();
                }, 5000);
            }
        };
    } catch (err) {
        console.warn('Failed to start authenticated EventSource:', err);
        closeRealtimeEventStream();
        // Retry automatically on transient failures (e.g. server restart) while user session remains valid
        if (window.AppState && AppState.token && !sseReconnectTimer) {
            sseReconnectTimer = setTimeout(() => {
                sseReconnectTimer = null;
                initRealtimeEventStream();
            }, 5000);
        }
    } finally {
        sseConnecting = false;
    }
}

function handleIncomingVideoLoss(ev) {
    // 1. If currently viewing matrix of this NVR, update the channel card immediately
    if (CameraState.currentNvrId === ev.nvr_id && CameraState.matrixData && CameraState.matrixData.channels) {
        const chItem = CameraState.matrixData.channels.find(c => c.channel_no === ev.channel_no);
        if (chItem) {
            chItem.status = ev.status; // "OFFLINE" or "ONLINE"
            chItem.is_online = ev.is_online;

            const onList = CameraState.matrixData.channels.filter(c => c.status === 'ONLINE');
            const offList = CameraState.matrixData.channels.filter(c => c.status === 'OFFLINE');

            CameraState.matrixData.online_count = onList.length;
            CameraState.matrixData.offline_count = offList.length;

            renderMatrixSummary(CameraState.matrixData);
            if (CameraState.viewMode === 'GRID') {
                renderMatrixGrid();
            }
        }
        loadNvrOfflineLogs(ev.nvr_id);
    }

    // 2. Update cached NVR lists without overwriting current NVR pagination/filters
    const applyOfflineChannelUpdate = (list) => {
        if (!Array.isArray(list)) return false;
        const nvrObj = list.find(n => n.id === ev.nvr_id);
        if (!nvrObj) return false;
        const offSet = new Set(nvrObj.offline_channels || []);
        if (ev.action === 'Start') {
            offSet.add(ev.channel_no);
        } else {
            offSet.delete(ev.channel_no);
        }
        nvrObj.offline_channels = Array.from(offSet).sort((a, b) => a - b);
        return true;
    };

    if (window.AppState && Array.isArray(AppState.nvrs)) {
        applyOfflineChannelUpdate(AppState.nvrs);
    }
    if (typeof NvrPageState !== 'undefined' && Array.isArray(NvrPageState.items)) {
        if (applyOfflineChannelUpdate(NvrPageState.items) && typeof renderNvrsList === 'function') {
            renderNvrsList(NvrPageState.items);
        }
    }

    // 3. Refresh Dashboard cards, LED strips & offline log table instantaneously when event arrives
    if (AppState.currentTab === 'dashboard') {
        if (typeof loadDashboardData === 'function') {
            loadDashboardData(false);
        } else if (typeof loadDashboardOfflineCameraLogs === 'function') {
            loadDashboardOfflineCameraLogs();
        }
    }

    // 4. Show live notification toast
    const isLoss = (ev.action === 'Start');
    const msg = isLoss
        ? `[${escapeHtml(ev.nvr_name)}] Kênh ${ev.channel_no} (${escapeHtml(ev.camera_name || 'Camera')}) mất tín hiệu!`
        : `[${escapeHtml(ev.nvr_name)}] Kênh ${ev.channel_no} (${escapeHtml(ev.camera_name || 'Camera')}) đã có tín hiệu trở lại.`;

    if (typeof showToast === 'function') {
        showToast(msg, isLoss ? 'warning' : 'success');
    }
}

function updateStreamBadgeUI(isConnected) {
    const badge = document.getElementById('matrixStreamStatusBadge');
    if (!badge) return;
    if (isConnected) {
        badge.className = 'hidden sm:inline-flex badge badge-online';
        badge.innerHTML = '<span class="status-dot online"></span><span>Sự kiện trực tiếp</span>';
    } else {
        badge.className = 'hidden sm:inline-flex badge badge-warning';
        badge.innerHTML = '<span class="status-dot warning"></span><span>Đang kết nối lại...</span>';
    }
}

// Real-time event stream is initialized strictly after authentication (auth.js / app.js)


