/**
 * Enterprise NVR Management System - Camera Online/Offline Monitoring Module
 * Dedicated Camera Monitor Tab (RPC2 + CGI live scanning, Table & 32-Channel Matrix,
 * Bulk Credentials, Scan History & CSV Export).
 */

const CamMonitorState = {
    overview: null,
    isScanningAll: false,
    scanningNvrIds: new Set(),
    selectedNvrId: 'all',
    statusFilter: 'configured', // configured | offline | online | inactive | all
    searchQuery: '',
    autoScanSec: 0,
    autoScanRemaining: 0,
    autoScanTimer: null,
    historyEntries: [],
    historyViewMode: 'timeline', // timeline | lost_table
};

function updateSidebarOfflineCamBadge(offlineCount) {
    const badge = document.getElementById('sidebarOfflineCamBadge');
    const mobileDot = document.getElementById('mobileOfflineCamDot');
    const n = Number(offlineCount) || 0;
    if (badge) {
        if (n > 0) {
            badge.textContent = String(n);
            badge.classList.remove('hidden');
        } else {
            badge.classList.add('hidden');
        }
    }
    if (mobileDot) {
        mobileDot.classList.toggle('hidden', n <= 0);
    }
}

/**
 * Jump directly to the Camera Monitor tab with optional NVR & status filters.
 */
function openCameraMonitorForNvr(nvrId = null, statusFilter = 'configured') {
    CamMonitorState.selectedNvrId = nvrId ? String(nvrId) : 'all';
    CamMonitorState.statusFilter = statusFilter || 'configured';
    if (typeof switchTab === 'function') {
        switchTab('cameras');
    }
}

function _applyCamMonitorRoleControls() {
    const isAdmin = typeof hasRole === 'function' && hasRole([ROLES.SUPER_ADMIN, ROLES.ADMIN]);
    const isManagerPlus = typeof hasRole === 'function' && hasRole([ROLES.SUPER_ADMIN, ROLES.ADMIN, ROLES.MANAGER]);

    const btnBulk = document.getElementById('btnCamBulkCreds');
    const btnAdd = document.getElementById('btnCamAddNvr');
    const btnScan = document.getElementById('btnCamScanAll');
    const btnClearHist = document.getElementById('btnClearCamHistory');

    if (btnBulk) btnBulk.classList.toggle('hidden', !isAdmin);
    if (btnAdd) btnAdd.classList.toggle('hidden', !isAdmin);
    if (btnScan) btnScan.classList.toggle('hidden', !isManagerPlus);
    if (btnClearHist) btnClearHist.classList.toggle('hidden', !isAdmin);
}

/**
 * Fetch persisted camera monitoring overview across all NVRs.
 */
async function loadCameraMonitorOverview(showLoading = false) {
    _applyCamMonitorRoleControls();

    const matrixListEl = document.getElementById('camMatrixList');
    if (showLoading && matrixListEl && !CamMonitorState.overview) {
        matrixListEl.innerHTML = `
            <div class="py-10 text-center ink-muted text-sm">
                <i class="ph ph-spinner-gap animate-spin ink-brand mr-2"></i>Đang nạp dữ liệu ma trận 32 kênh...
            </div>
        `;
    }

    try {
        const data = await apiRequest('/cameras/overview');
        CamMonitorState.overview = data;
        renderCameraMonitorAll();
    } catch (err) {
        console.error('Failed to load camera overview:', err);
        if (matrixListEl) {
            matrixListEl.innerHTML = `
                <div class="py-8 text-center ink-error text-sm">
                    <i class="ph ph-warning-circle mr-1.5"></i>Lỗi tải dữ liệu camera: ${escapeHtml(err.message)}
                </div>
            `;
        }
    }
}

function _matchesCamStatusFilter(cam, filter) {
    const st = (cam.status || '').toUpperCase();
    if (filter === 'all') return true;
    if (filter === 'configured') return st === 'ONLINE' || st === 'OFFLINE' || st === 'WARNING';
    if (filter === 'offline') return st === 'OFFLINE' || st === 'WARNING';
    if (filter === 'online') return st === 'ONLINE';
    if (filter === 'inactive') return st === 'UNASSIGNED' || st === 'DISABLED';
    return true;
}

function getFilteredMonitorCameras() {
    const data = CamMonitorState.overview;
    if (!data || !Array.isArray(data.nvrs)) return [];

    const q = CamMonitorState.searchQuery.trim().toLowerCase();
    const selNvr = String(CamMonitorState.selectedNvrId || 'all');
    const rows = [];

    for (const nvr of data.nvrs) {
        if (selNvr !== 'all' && String(nvr.nvr_id) !== selNvr) continue;
        for (const ch of (nvr.channels || [])) {
            if (!_matchesCamStatusFilter(ch, CamMonitorState.statusFilter)) continue;
            if (q) {
                const hay = `${nvr.name} ${nvr.ip} ch${ch.channel_no} ch${String(ch.channel_no).padStart(2, '0')} kênh ${ch.channel_no} ${ch.name} ${ch.camera_ip || ''} ${ch.status_label || ''} ${ch.raw_state || ''}`.toLowerCase();
                if (!hay.includes(q)) continue;
            }
            rows.push(ch);
        }
    }

    const rank = { OFFLINE: 0, WARNING: 1, ONLINE: 2, DISABLED: 3, UNASSIGNED: 4 };
    rows.sort((a, b) => {
        const diff = (rank[a.status] ?? 9) - (rank[b.status] ?? 9);
        if (diff !== 0) return diff;
        if (a.nvr_name !== b.nvr_name) return a.nvr_name.localeCompare(b.nvr_name, 'vi');
        return a.channel_no - b.channel_no;
    });
    return rows;
}

function renderCameraMonitorAll() {
    const data = CamMonitorState.overview;
    if (!data) return;

    _applyCamMonitorRoleControls();
    renderCameraMonitorKpis(data);
    renderCameraMonitorNvrCards(data);
    renderCameraMonitorNvrSelect(data);
    _syncCamFilterPillUI();
    renderCameraMonitorMatrix();
}

function renderCameraMonitorKpis(data) {
    const t = data.totals || {};
    const offlineTotal = (t.offline || 0) + (t.warning || 0);
    updateSidebarOfflineCamBadge(offlineTotal);

    const bgBadge = document.getElementById('camBgPollBadge');
    if (bgBadge && data.poll_interval_seconds) {
        bgBadge.innerHTML = `<span class="w-1.5 h-1.5 rounded-full bg-emerald-400 animate-pulse"></span><span>Quét nền: ${data.poll_interval_seconds}s/lần</span>`;
    }

    const nvrVal = document.getElementById('camKpiNvrValue');
    if (nvrVal) nvrVal.textContent = `${t.nvr_online || 0} / ${t.nvr_total || 0}`;

    const nvrSub = document.getElementById('camKpiNvrSub');
    if (nvrSub) {
        if ((t.nvr_total || 0) === 0) {
            nvrSub.textContent = 'Chưa có đầu ghi NVR nào';
        } else if ((t.nvr_offline || 0) > 0) {
            nvrSub.textContent = `${t.nvr_offline} đầu ghi mất kết nối`;
            nvrSub.className = 'text-[11px] text-rose-400 mt-1 truncate font-medium';
        } else if ((t.nvr_warning || 0) > 0) {
            nvrSub.textContent = `${t.nvr_warning} đầu ghi có cảnh báo`;
            nvrSub.className = 'text-[11px] text-amber-400 mt-1 truncate font-medium';
        } else {
            nvrSub.textContent = 'Tất cả đầu ghi hoạt động tốt';
            nvrSub.className = 'text-[11px] text-emerald-400 mt-1 truncate';
        }
    }

    const onVal = document.getElementById('camKpiOnlineValue');
    if (onVal) onVal.textContent = String(t.online || 0);
    const onSub = document.getElementById('camKpiOnlineSub');
    if (onSub) onSub.textContent = `Trên tổng ${t.configured || 0} camera đã cấu hình`;

    const offVal = document.getElementById('camKpiOfflineValue');
    if (offVal) offVal.textContent = String(offlineTotal);
    const pillOff = document.getElementById('camPillOfflineCount');
    if (pillOff) pillOff.textContent = String(offlineTotal);

    const offCard = document.getElementById('camKpiOfflineCard');
    if (offCard) {
        offCard.style.borderTop = offlineTotal > 0 ? '2px solid var(--status-error)' : '';
        offCard.classList.toggle('bg-rose-950/20', offlineTotal > 0);
    }
    const offSub = document.getElementById('camKpiOfflineSub');
    if (offSub) {
        offSub.textContent = offlineTotal > 0
            ? 'Nhấn để lọc ngay camera đang mất'
            : 'Không có camera bị mất kết nối';
    }

    const upVal = document.getElementById('camKpiUptimeValue');
    const upBar = document.getElementById('camKpiUptimeBar');
    if ((t.configured || 0) > 0) {
        const pct = Number(t.uptime_percentage || 0).toFixed(1);
        if (upVal) upVal.textContent = `${pct}%`;
        if (upBar) {
            upBar.style.width = `${pct}%`;
            upBar.className = 'h-1.5 rounded-full transition-all duration-500 ' +
                (pct >= 98 ? 'bg-emerald-500' : (pct >= 90 ? 'bg-amber-500' : 'bg-rose-500'));
        }
    } else {
        if (upVal) upVal.textContent = '—';
        if (upBar) upBar.style.width = '0%';
    }

    const scanMeta = document.getElementById('camKpiScanMeta');
    const subEl = document.getElementById('camLastScanSubtitle');
    if (data.scanned_at) {
        const durTxt = data.duration_ms ? ` (${(data.duration_ms / 1000).toFixed(2)}s)` : '';
        const formatted = formatDate(data.scanned_at);
        if (scanMeta) scanMeta.textContent = `Quét lúc ${formatted}${durTxt}`;
        if (subEl) subEl.textContent = `Lần quét gần nhất: ${formatted}${durTxt} — hỗ trợ Web RPC2 & HTTP CGI`;
    } else {
        if (scanMeta) scanMeta.textContent = 'Chưa có dữ liệu quét';
    }

    const empVal = document.getElementById('camKpiEmptyValue');
    if (empVal) empVal.textContent = String((t.empty || 0) + (t.disabled || 0));
}

function renderCameraMonitorNvrSelect(data) {
    const sel = document.getElementById('camNvrFilterSelect');
    if (!sel) return;
    const nvrs = data.nvrs || [];
    const current = String(CamMonitorState.selectedNvrId || 'all');
    sel.innerHTML = '<option value="all">Tất cả đầu ghi</option>' +
        nvrs.map(n => `<option value="${n.nvr_id}">${escapeHtml(n.name)} (${escapeHtml(n.ip)})</option>`).join('');
    const exists = nvrs.some(n => String(n.nvr_id) === current);
    sel.value = exists ? current : 'all';
    if (!exists) CamMonitorState.selectedNvrId = 'all';

    const clearBtn = document.getElementById('btnCamClearNvrFilter');
    if (clearBtn) clearBtn.classList.toggle('hidden', CamMonitorState.selectedNvrId === 'all');
}

function renderCameraMonitorNvrCards(data) {
    const nvrs = data.nvrs || [];
    const countBadge = document.getElementById('camNvrCountBadge');
    if (countBadge) countBadge.textContent = String(nvrs.length);

    const grid = document.getElementById('camNvrCardsGrid');
    if (!grid) return;

    if (nvrs.length === 0) {
        grid.innerHTML = `
            <div class="col-span-full py-8 text-center text-slate-400 text-xs">
                Chưa có đầu ghi NVR nào. Nhấn <strong>+ Thêm NVR</strong> để bắt đầu giám sát camera.
            </div>
        `;
        return;
    }

    const isAdmin = typeof hasRole === 'function' && hasRole([ROLES.SUPER_ADMIN, ROLES.ADMIN]);
    const isManagerPlus = typeof hasRole === 'function' && hasRole([ROLES.SUPER_ADMIN, ROLES.ADMIN, ROLES.MANAGER]);

    grid.innerHTML = nvrs.map(nvr => {
        const isSelected = String(CamMonitorState.selectedNvrId) === String(nvr.nvr_id);
        const isScanningThis = CamMonitorState.scanningNvrIds.has(nvr.nvr_id);
        const isOfflineNvr = nvr.nvr_status === 'OFFLINE';
        const hasIssues = isOfflineNvr || (nvr.offline || 0) > 0 || (nvr.warning || 0) > 0 || Boolean(nvr.error);
        const isHealthy = !hasIssues && (nvr.online || 0) > 0;

        let borderCls = 'border-slate-800/90 hover:border-slate-700';
        if (isSelected) {
            borderCls = 'border-amber-500/80 ring-1 ring-amber-500/35 bg-amber-500/5';
        } else if (hasIssues) {
            borderCls = 'border-rose-500/45 bg-rose-950/10 hover:border-rose-500/80';
        } else if (isHealthy) {
            borderCls = 'border-slate-800/90 hover:border-emerald-500/50';
        }

        const dotCls = isOfflineNvr ? 'offline' : (hasIssues ? 'warning' : (isHealthy ? 'online' : ''));
        const webUrl = `${nvr.scheme || 'http'}://${nvr.ip}:${nvr.port}`;

        const statsRow = nvr.error
            ? `<div class="text-[13px] status-box-error rounded-md px-3 py-1.5 leading-snug line-clamp-2" title="${escapeHtml(nvr.error)}">${escapeHtml(nvr.error)}</div>`
            : `
                <div class="flex items-center justify-between text-[13px] font-mono surface-subtle px-3 py-1.5 rounded-md">
                    <div class="flex items-center gap-3">
                        <span class="ink-online font-bold">${nvr.online || 0} <span class="font-normal text-xs">On</span></span>
                        <span class="${(nvr.offline || 0) > 0 ? 'ink-error font-bold' : 'ink-muted'}">${nvr.offline || 0} <span class="font-normal text-xs">Off</span></span>
                        <span class="ink-muted">${(nvr.empty || 0) + (nvr.disabled || 0)} <span class="font-normal text-xs">Trống</span></span>
                    </div>
                    <span class="text-xs ink-muted">${nvr.latency_ms ? `${nvr.latency_ms}ms` : '--'}</span>
                </div>
            `;

        let cardBorderStyle = 'border-color: var(--border-default);';
        if (isSelected) {
            cardBorderStyle = 'border-color: var(--brand-primary); box-shadow: 0 0 0 2px var(--brand-primary-soft);';
        } else if (hasIssues) {
            cardBorderStyle = 'border-color: var(--status-error-border); box-shadow: inset 0 3px 0 0 var(--status-error);';
        }

        return `
            <div class="cam-nvr-card surface-panel p-3.5 flex flex-col justify-between gap-3 cursor-pointer" style="${cardBorderStyle}"
                onclick="selectCamMonitorNvr('${nvr.nvr_id}')">
                <div class="flex items-start justify-between gap-2">
                    <div class="min-w-0">
                        <div class="flex items-center gap-2">
                            <span class="status-dot ${dotCls} flex-shrink-0"></span>
                            <span class="font-display text-[15px] font-bold ink-primary truncate">${escapeHtml(nvr.name)}</span>
                        </div>
                        <div class="text-xs font-mono ink-muted mt-0.5 truncate">${escapeHtml(nvr.scheme || 'http')}://${escapeHtml(nvr.ip)}:${nvr.port}</div>
                    </div>
                    <div class="flex flex-col items-end gap-1 flex-shrink-0">
                        ${nvr.used_protocol ? `<span class="badge badge-online font-mono text-[11px] py-0.5 px-1.5">${escapeHtml(nvr.used_protocol)}</span>` : ''}
                        ${nvr.model ? `<span class="badge badge-neutral font-mono text-[11px] py-0.5 px-1.5 max-w-[125px] truncate" title="${escapeHtml(nvr.model)}">${escapeHtml(nvr.model)}</span>` : ''}
                    </div>
                </div>

                ${statsRow}

                <div class="flex items-center justify-between pt-2 border-t text-xs" style="border-color: var(--border-default);">
                    <span class="ink-muted font-mono">${nvr.total_slots || 32} kênh</span>
                    <div class="flex items-center gap-1.5" onclick="event.stopPropagation()">
                        ${isManagerPlus ? `
                            <button type="button" onclick="runCameraScanSingle(${nvr.nvr_id})" ${isScanningThis ? 'disabled' : ''}
                                class="btn btn-secondary btn-sm py-1 px-2.5 min-h-[30px] text-xs">
                                <i class="ph ${isScanningThis ? 'ph-spinner-gap animate-spin' : 'ph-arrows-clockwise'} text-sm"></i><span>${isScanningThis ? 'Quét...' : 'Quét'}</span>
                            </button>
                        ` : ''}
                        ${isAdmin ? `
                            <button type="button" onclick="openNvrModal(${nvr.nvr_id})"
                                class="btn btn-secondary btn-sm py-1 px-2.5 min-h-[30px] text-xs">
                                Sửa
                            </button>
                        ` : ''}
                        <a href="${escapeHtml(webUrl)}" target="_blank" rel="noopener"
                            class="btn btn-ghost btn-sm py-1 px-2 min-h-[30px] text-xs ink-brand font-mono" title="Mở giao diện Web đầu ghi">
                            Web ↗
                        </a>
                    </div>
                </div>
            </div>
        `;
    }).join('');
}

function _renderStatusBadgeHtml(cam) {
    const st = (cam.status || '').toUpperCase();
    const label = escapeHtml(cam.status_label || st);
    if (st === 'ONLINE') {
        return `<span class="badge badge-online"><span class="status-dot online"></span>${label}</span>`;
    }
    if (st === 'OFFLINE') {
        return `<span class="badge badge-offline"><span class="status-dot offline"></span>${label}</span>`;
    }
    if (st === 'WARNING') {
        return `<span class="badge badge-warning"><span class="status-dot warning"></span>${label}</span>`;
    }
    return `<span class="badge badge-neutral">${label}</span>`;
}

function renderCameraMonitorMatrix() {
    const data = CamMonitorState.overview;
    const listEl = document.getElementById('camMatrixList');
    if (!data || !listEl) return;

    const visibleRows = getFilteredMonitorCameras();
    const countBadge = document.getElementById('camFilteredCountBadge');
    if (countBadge) countBadge.textContent = String(visibleRows.length);

    if ((data.nvrs || []).length === 0) {
        listEl.innerHTML = '<div class="py-10 text-center text-slate-500 text-xs">Chưa có đầu ghi nào. Nhấn <strong>+ Thêm NVR</strong> hoặc <strong>Quét Tất Cả Camera</strong> để bắt đầu.</div>';
        return;
    }

    const selNvr = String(CamMonitorState.selectedNvrId || 'all');
    const q = CamMonitorState.searchQuery.trim().toLowerCase();
    const nvrs = (data.nvrs || []).filter(n => selNvr === 'all' || String(n.nvr_id) === selNvr);

    if (nvrs.length === 0) {
        listEl.innerHTML = '<div class="py-10 text-center text-slate-500 text-xs">Chưa có dữ liệu ma trận kênh.</div>';
        return;
    }

    listEl.innerHTML = nvrs.map(nvr => {
        const chs = nvr.channels || [];
        if (chs.length === 0) {
            return `
                <div class="rounded-xl border border-slate-800 p-3 bg-slate-900/40 flex items-center justify-between text-xs">
                    <div>
                        <strong class="text-white">${escapeHtml(nvr.name)}</strong>
                        <span class="font-mono text-slate-500 ml-2">${escapeHtml(nvr.ip)}:${nvr.port}</span>
                    </div>
                    <span class="text-rose-400">${escapeHtml(nvr.error || 'Chưa quét dữ liệu kênh')}</span>
                </div>
            `;
        }

        const cellsHtml = chs.map(ch => {
            const stMatch = _matchesCamStatusFilter(ch, CamMonitorState.statusFilter);
            let qMatch = true;
            if (q) {
                const hay = `${nvr.name} ch${ch.channel_no} ch${String(ch.channel_no).padStart(2, '0')} ${ch.name} ${ch.camera_ip || ''}`.toLowerCase();
                qMatch = hay.includes(q);
            }
            const dimmed = !(stMatch && qMatch) ? 'dimmed' : '';
            const stLower = (ch.status || 'unassigned').toLowerCase();
            const tip = `${nvr.name} • CH${String(ch.channel_no).padStart(2, '0')} • ${ch.name} • ${ch.camera_ip || 'Chưa có IP'} • ${ch.status_label}`;
            return `
                <button type="button"
                    class="cam-matrix-cell st-${stLower} ${dimmed}"
                    title="${escapeHtml(tip)}"
                    onmouseenter="showCamMatrixDetail(${nvr.nvr_id}, ${ch.channel_no})"
                    onclick="showCamMatrixDetail(${nvr.nvr_id}, ${ch.channel_no}, true)">
                    ${String(ch.channel_no).padStart(2, '0')}
                </button>
            `;
        }).join('');

        return `
            <div class="surface-panel p-4 space-y-3">
                <div class="flex flex-wrap items-center justify-between gap-2 text-sm">
                    <div class="flex flex-wrap items-center gap-2.5">
                        <strong class="component-title">${escapeHtml(nvr.name)}</strong>
                        <span class="font-mono text-[13px] ink-muted">${escapeHtml(nvr.ip)}:${nvr.port}</span>
                        ${nvr.used_protocol ? `<span class="badge badge-online font-mono text-xs">${escapeHtml(nvr.used_protocol)}</span>` : ''}
                    </div>
                    <div class="flex items-center gap-3 font-mono text-[13px]">
                        <span class="ink-online font-bold">${nvr.online || 0} Online</span>
                        <span class="${(nvr.offline || 0) > 0 ? 'ink-error font-bold' : 'ink-muted'}">${nvr.offline || 0} Offline</span>
                        <span class="ink-muted">${(nvr.empty || 0) + (nvr.disabled || 0)} Trống</span>
                    </div>
                </div>
                <div class="cam-matrix-grid">${cellsHtml}</div>
            </div>
        `;
    }).join('');
}

function showCamMatrixDetail(nvrId, channelNo, openSnapIfClicked = false) {
    const data = CamMonitorState.overview;
    if (!data) return;
    const nvr = (data.nvrs || []).find(n => n.nvr_id === nvrId);
    if (!nvr) return;
    const ch = (nvr.channels || []).find(c => c.channel_no === channelNo);
    if (!ch) return;

    const bar = document.getElementById('camMatrixDetailBar');
    if (bar) {
        bar.classList.remove('hidden');
        bar.innerHTML = `
            <div class="flex flex-wrap items-center gap-3">
                ${_renderStatusBadgeHtml(ch)}
                <strong class="ink-primary">${escapeHtml(nvr.name)}</strong>
                <span class="font-mono ink-brand font-bold">CH${String(ch.channel_no).padStart(2, '0')}</span>
                <span class="ink-primary font-semibold">${escapeHtml(ch.name)}</span>
                <span class="font-mono ink-secondary">${escapeHtml(ch.camera_ip || 'Không có IP')}</span>
                <span class="font-mono ink-muted text-[13px]">(${escapeHtml(ch.raw_state || ch.status)})</span>
            </div>
            ${ch.status !== 'UNASSIGNED' && ch.status !== 'DISABLED' ? `
                <button type="button" onclick="openSnapshotModal(${ch.nvr_id}, ${ch.channel_no}, '${escapeHtml(ch.name)}', '${escapeHtml(ch.camera_ip || '')}', '${escapeHtml(ch.device_type || '')}')"
                    class="btn btn-secondary btn-sm">
                    <i class="ph ph-camera ink-brand text-base"></i><span>Xem ảnh trực tiếp</span>
                </button>
            ` : ''}
        `;
    }

    if (openSnapIfClicked && ch.status === 'ONLINE') {
        openSnapshotModal(ch.nvr_id, ch.channel_no, ch.name, ch.camera_ip || '', ch.device_type || '');
    }
}

// =========================================================================
// FILTERS, VIEW MODE, LIVE SCAN ACTIONS & AUTO-REFRESH
// =========================================================================
function _syncCamFilterPillUI() {
    document.querySelectorAll('#camStatusFilterPills [data-cam-status]').forEach(btn => {
        btn.classList.toggle('active', btn.dataset.camStatus === CamMonitorState.statusFilter);
    });
}

function setCamStatusFilter(filter) {
    CamMonitorState.statusFilter = filter;
    renderCameraMonitorAll();
}

function selectCamMonitorNvr(nvrId) {
    const next = String(nvrId || 'all');
    if (CamMonitorState.selectedNvrId === next && next !== 'all') {
        CamMonitorState.selectedNvrId = 'all';
    } else {
        CamMonitorState.selectedNvrId = next;
    }
    renderCameraMonitorAll();
}

function onCamSearchInput(val) {
    CamMonitorState.searchQuery = val || '';
    const clr = document.getElementById('btnCamClearSearch');
    if (clr) clr.classList.toggle('hidden', !CamMonitorState.searchQuery);
    renderCameraMonitorAll();
}

function clearCamSearch() {
    const inp = document.getElementById('camSearchInput');
    if (inp) inp.value = '';
    onCamSearchInput('');
}

async function runCameraScanAll(silent = false) {
    if (CamMonitorState.isScanningAll) return;
    CamMonitorState.isScanningAll = true;

    const btn = document.getElementById('btnCamScanAll');
    const icon = document.getElementById('camScanAllIcon');
    const text = document.getElementById('btnCamScanAllText');
    if (btn) btn.disabled = true;
    if (icon) icon.className = 'ph ph-spinner-gap animate-spin text-sm';
    if (text) text.textContent = 'Đang quét...';

    const refreshMeta = Boolean(document.getElementById('camForceRefreshMeta')?.checked);

    try {
        const data = await apiRequest(`/cameras/scan-all?refresh_meta=${refreshMeta ? 'true' : 'false'}`, 'POST');
        CamMonitorState.overview = data;
        renderCameraMonitorAll();
        if (!silent) {
            const t = data.totals || {};
            const sec = data.duration_ms ? `${(data.duration_ms / 1000).toFixed(2)}s` : '';
            showToast(
                `Quét xong ${t.nvr_total || 0} đầu ghi ${sec ? `(${sec})` : ''}: ${t.online || 0} Online, ${(t.offline || 0) + (t.warning || 0)} Offline`,
                ((t.offline || 0) + (t.nvr_offline || 0)) > 0 ? 'warning' : 'success'
            );
        }
    } catch (err) {
        if (!silent) showToast(`Lỗi quét camera: ${err.message}`, 'error');
    } finally {
        CamMonitorState.isScanningAll = false;
        if (btn) btn.disabled = false;
        if (icon) icon.className = 'ph ph-radar text-sm';
        if (text) text.textContent = 'Quét Tất Cả Camera';
        _resetCamAutoScanCountdown();
    }
}

async function runCameraScanSingle(nvrId) {
    if (CamMonitorState.scanningNvrIds.has(nvrId)) return;
    CamMonitorState.scanningNvrIds.add(nvrId);
    if (CamMonitorState.overview) renderCameraMonitorNvrCards(CamMonitorState.overview);

    const refreshMeta = Boolean(document.getElementById('camForceRefreshMeta')?.checked);
    try {
        const res = await apiRequest(`/cameras/scan/${nvrId}?refresh_meta=${refreshMeta ? 'true' : 'false'}`, 'POST');
        await loadCameraMonitorOverview(false);
        const card = res.nvr;
        if (card) {
            if (card.error) {
                showToast(`${card.name}: ${card.error}`, 'warning');
            } else {
                showToast(
                    `${card.name} (${card.used_protocol || 'OK'}): ${card.online} Online, ${card.offline} Offline (${card.latency_ms || 0}ms)`,
                    card.offline > 0 ? 'warning' : 'success'
                );
            }
        }
    } catch (err) {
        showToast(`Lỗi quét đầu ghi: ${err.message}`, 'error');
    } finally {
        CamMonitorState.scanningNvrIds.delete(nvrId);
        if (CamMonitorState.overview) renderCameraMonitorNvrCards(CamMonitorState.overview);
    }
}

function onCamAutoScanChange(secVal) {
    CamMonitorState.autoScanSec = Number(secVal) || 0;
    _resetCamAutoScanCountdown();
}

function _resetCamAutoScanCountdown() {
    clearInterval(CamMonitorState.autoScanTimer);
    const badge = document.getElementById('camAutoScanCountdown');
    if (!CamMonitorState.autoScanSec) {
        if (badge) badge.classList.add('hidden');
        return;
    }
    CamMonitorState.autoScanRemaining = CamMonitorState.autoScanSec;
    if (badge) {
        badge.textContent = `${CamMonitorState.autoScanRemaining}s`;
        badge.classList.remove('hidden');
    }
    CamMonitorState.autoScanTimer = setInterval(() => {
        CamMonitorState.autoScanRemaining--;
        if (CamMonitorState.autoScanRemaining <= 0) {
            clearInterval(CamMonitorState.autoScanTimer);
            if (AppState.currentTab === 'cameras') {
                runCameraScanAll(true);
            } else {
                _resetCamAutoScanCountdown();
            }
        } else if (badge) {
            badge.textContent = `${CamMonitorState.autoScanRemaining}s`;
        }
    }, 1000);
}

// =========================================================================
// CSV EXPORT
// =========================================================================
function _downloadCsvFile(filename, headers, rows) {
    const esc = (v) => {
        const s = String(v ?? '');
        if (/[",\r\n]/.test(s)) return `"${s.replace(/"/g, '""')}"`;
        return s;
    };
    const lines = [headers.map(esc).join(','), ...rows.map(r => r.map(esc).join(','))];
    const blob = new Blob(['\ufeff' + lines.join('\r\n')], { type: 'text/csv;charset=utf-8;' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
    URL.revokeObjectURL(url);
}

function exportCurrentCamerasCsv() {
    const rows = getFilteredMonitorCameras();
    if (rows.length === 0) {
        showToast('Không có dữ liệu camera trong bộ lọc hiện tại để xuất.', 'warning');
        return;
    }
    const headers = ['STT', 'Trạng thái', 'Đầu ghi NVR', 'IP Đầu ghi', 'Kênh', 'Tên Camera', 'IP Camera', 'Trạng thái NVR trả về', 'Lần quét gần nhất'];
    const dataRows = rows.map((c, idx) => [
        idx + 1,
        c.status_label || c.status,
        c.nvr_name,
        `${c.nvr_ip}:${c.nvr_port}`,
        `CH${String(c.channel_no).padStart(2, '0')}`,
        c.name,
        c.camera_ip || '',
        c.raw_state || '',
        c.last_polled_at ? formatDate(c.last_polled_at) : '',
    ]);
    const ts = new Date().toISOString().slice(0, 19).replace(/[:T]/g, '-');
    _downloadCsvFile(`camera_status_${ts}.csv`, headers, dataRows);
    showToast(`Đã xuất ${rows.length} dòng camera ra file CSV!`);
}

// =========================================================================
// BULK CREDENTIALS MODAL
// =========================================================================
async function openBulkCredentialsModal() {
    if (!hasRole([ROLES.SUPER_ADMIN, ROLES.ADMIN])) return;
    const modal = document.getElementById('modalBulkNvrCreds');
    if (!modal) {
        // Ensure cameras tab HTML is mounted; if invoked from NVRs tab, modal lives in tabPane-cameras DOM (already mounted by ViewRouter)
        showToast('Không tìm thấy hộp thoại cài đặt nhanh.', 'error');
        return;
    }

    document.getElementById('bulkCredUsername').value = 'admin';
    document.getElementById('bulkCredPassword').value = '';
    document.getElementById('bulkCredScheme').value = '';
    document.getElementById('bulkCredProtocol').value = '';

    let nvrs = (CamMonitorState.overview?.nvrs || []).map(n => ({ id: n.nvr_id, name: n.name, ip: n.ip, port: n.port }));
    if (nvrs.length === 0) {
        try {
            const res = await apiRequest('/nvrs?limit=100');
            nvrs = (res.items || []).map(n => ({ id: n.id, name: n.name, ip: n.ip, port: n.port }));
        } catch {
            nvrs = [];
        }
    }

    const grid = document.getElementById('bulkNvrCheckboxesGrid');
    grid.innerHTML = nvrs.length > 0
        ? nvrs.map(n => `
            <label class="flex items-center space-x-2 p-1.5 rounded hover:bg-slate-800/60 text-xs cursor-pointer">
                <input type="checkbox" name="bulkNvrTarget" value="${n.id}" checked class="rounded border-slate-700 text-sky-500 focus:ring-0">
                <span class="truncate"><strong class="text-white">${escapeHtml(n.name)}</strong> <span class="text-[10px] font-mono text-slate-400">(${escapeHtml(n.ip)}:${n.port})</span></span>
            </label>
        `).join('')
        : '<div class="col-span-full text-center text-slate-500 text-xs py-2">Chưa có đầu ghi nào.</div>';

    modal.classList.remove('hidden');
}

function closeBulkCredentialsModal() {
    const modal = document.getElementById('modalBulkNvrCreds');
    if (modal) modal.classList.add('hidden');
}

function toggleAllBulkNvrCheckboxes(checked) {
    document.querySelectorAll('input[name="bulkNvrTarget"]').forEach(cb => { cb.checked = checked; });
}

async function handleBulkCredentialsSubmit(event) {
    event.preventDefault();
    const ids = Array.from(document.querySelectorAll('input[name="bulkNvrTarget"]:checked')).map(cb => parseInt(cb.value, 10));
    if (ids.length === 0) {
        showToast('Vui lòng chọn ít nhất 1 đầu ghi.', 'warning');
        return;
    }

    const username = document.getElementById('bulkCredUsername').value.trim();
    const password = document.getElementById('bulkCredPassword').value;
    const scheme = document.getElementById('bulkCredScheme').value;
    const protocol = document.getElementById('bulkCredProtocol').value;
    const rescanAfter = Boolean(document.getElementById('bulkCredRescanAfter').checked);

    const payload = { nvr_ids: ids, rescan_after: rescanAfter };
    if (username) payload.username = username;
    if (password) payload.password = password;
    if (scheme) payload.scheme = scheme;
    if (protocol) payload.protocol = protocol;

    const btn = document.getElementById('btnSubmitBulkCreds');
    const orig = btn.innerHTML;
    btn.disabled = true;
    btn.innerHTML = '<i class="ph ph-spinner-gap animate-spin text-base"></i><span>Đang áp dụng...</span>';

    try {
        const res = await apiRequest('/nvrs/bulk-credentials', 'POST', payload);
        showToast(res.message || 'Đã cập nhật hàng loạt thành công!');
        closeBulkCredentialsModal();
        if (res.scan) {
            CamMonitorState.overview = res.scan;
            renderCameraMonitorAll();
        } else if (AppState.currentTab === 'cameras') {
            await loadCameraMonitorOverview(false);
        }
        if (typeof loadNvrsList === 'function' && AppState.currentTab === 'nvrs') {
            loadNvrsList(false);
        }
    } catch (err) {
        showToast(`Lỗi cập nhật hàng loạt: ${err.message}`, 'error');
    } finally {
        btn.disabled = false;
        btn.innerHTML = orig;
    }
}

// =========================================================================
// CAMERA SCAN HISTORY MODAL
// =========================================================================
async function openCameraHistoryModal() {
    const modal = document.getElementById('modalCameraHistory');
    if (!modal) return;
    modal.classList.remove('hidden');

    const sel = document.getElementById('camHistNvrFilter');
    if (sel) {
        const nvrs = CamMonitorState.overview?.nvrs || [];
        sel.innerHTML = '<option value="">Tất cả đầu ghi</option>' +
            nvrs.map(n => `<option value="${n.nvr_id}">${escapeHtml(n.name)}</option>`).join('');
    }
    await loadCameraHistoryData();
}

function closeCameraHistoryModal() {
    const modal = document.getElementById('modalCameraHistory');
    if (modal) modal.classList.add('hidden');
}

function setCamHistoryViewMode(mode) {
    CamMonitorState.historyViewMode = mode === 'lost_table' ? 'lost_table' : 'timeline';
    const isLost = CamMonitorState.historyViewMode === 'lost_table';

    const btnT = document.getElementById('btnCamHistTimeline');
    const btnL = document.getElementById('btnCamHistLostTable');
    const listEl = document.getElementById('camHistTimelineList');
    const tblEl = document.getElementById('camHistLostTableWrap');

    if (btnT) btnT.classList.toggle('active', !isLost);
    if (btnL) btnL.classList.toggle('active', isLost);
    if (listEl) listEl.classList.toggle('hidden', isLost);
    if (tblEl) tblEl.classList.toggle('hidden', !isLost);

    renderCameraHistoryView();
}

async function loadCameraHistoryData() {
    const nvrId = document.getElementById('camHistNvrFilter')?.value || '';
    const onlyIssues = document.getElementById('camHistOnlyIssues')?.checked ? 'true' : 'false';

    let url = `/cameras/history?limit=150&only_issues=${onlyIssues}`;
    if (nvrId) url += `&nvr_id=${encodeURIComponent(nvrId)}`;

    try {
        const data = await apiRequest(url);
        CamMonitorState.historyEntries = data.entries || [];
        const lostRows = _extractHistoryLostRows();
        const badge = document.getElementById('camHistLostBadge');
        if (badge) badge.textContent = String(lostRows.length);
        const meta = document.getElementById('camHistMetaSub');
        if (meta) {
            meta.textContent = `Tổng ${data.total_stored} lần quét đã lưu (${data.issue_count} lần có sự cố) • ${lostRows.length} lượt camera mất tín hiệu`;
        }
        renderCameraHistoryView();
    } catch (err) {
        const listEl = document.getElementById('camHistTimelineList');
        if (listEl) listEl.innerHTML = `<div class="py-8 text-center text-rose-400 text-xs">Lỗi tải lịch sử: ${escapeHtml(err.message)}</div>`;
    }
}

function _extractHistoryLostRows() {
    const rows = [];
    for (const entry of (CamMonitorState.historyEntries || [])) {
        const ts = formatDate(entry.scanned_at);
        for (const n of (entry.nvrs || [])) {
            if (n.nvr_status === 'OFFLINE' || n.error) {
                rows.push({
                    nvr_name: n.name,
                    channel: 'ALL',
                    camera_name: `Toàn bộ đầu ghi (${n.error || 'Mất kết nối NVR'})`,
                    camera_ip: `${n.ip}:${n.port}`,
                    time: ts,
                });
                continue;
            }
            for (const c of (n.offline_cameras || [])) {
                rows.push({
                    nvr_name: n.name,
                    channel: `CH${String(c.channel).padStart(2, '0')}`,
                    camera_name: c.name,
                    camera_ip: c.camera_ip || '—',
                    time: ts,
                });
            }
        }
    }
    return rows;
}

function renderCameraHistoryView() {
    if (CamMonitorState.historyViewMode === 'lost_table') {
        const tbody = document.getElementById('camHistLostTableBody');
        if (!tbody) return;
        const rows = _extractHistoryLostRows();
        if (rows.length === 0) {
            tbody.innerHTML = '<tr><td colspan="6" class="py-10 text-center text-slate-500 text-xs">Không có camera mất tín hiệu nào trong lịch sử đang lọc.</td></tr>';
            return;
        }
        tbody.innerHTML = rows.map((r, idx) => `
            <tr class="bg-rose-950/15">
                <td class="font-mono text-slate-400">${idx + 1}</td>
                <td class="font-bold text-white">${escapeHtml(r.nvr_name)}</td>
                <td class="font-mono text-amber-300 font-bold">${escapeHtml(r.channel)}</td>
                <td class="text-slate-200">${escapeHtml(r.camera_name)}</td>
                <td class="font-mono text-sky-400 text-xs">${escapeHtml(r.camera_ip)}</td>
                <td class="font-mono text-rose-400 text-xs whitespace-nowrap">${escapeHtml(r.time)}</td>
            </tr>
        `).join('');
        return;
    }

    const listEl = document.getElementById('camHistTimelineList');
    if (!listEl) return;
    const entries = CamMonitorState.historyEntries || [];
    if (entries.length === 0) {
        listEl.innerHTML = '<div class="py-10 text-center text-slate-500 text-xs">Chưa có lịch sử quét nào. Hãy bấm <strong>Quét tất cả Camera</strong> để ghi nhận.</div>';
        return;
    }

    listEl.innerHTML = entries.map(entry => {
        const ts = formatDate(entry.scanned_at);
        const sec = ((entry.duration_ms || 0) / 1000).toFixed(2);
        const issueNvrs = (entry.nvrs || []).filter(n => (n.offline || 0) > 0 || (n.warning || 0) > 0 || n.nvr_status === 'OFFLINE' || n.error);

        const bodyHtml = issueNvrs.length > 0
            ? issueNvrs.map(n => {
                if (n.nvr_status === 'OFFLINE' || n.error) {
                    return `<div class="text-xs text-rose-400"><strong>${escapeHtml(n.name)}</strong>: ${escapeHtml(n.error || 'Mất kết nối đầu ghi')}</div>`;
                }
                const chips = (n.offline_cameras || []).map(c =>
                    `<span class="inline-flex items-center space-x-1 px-2 py-0.5 rounded bg-rose-500/15 border border-rose-500/30 text-rose-300 text-[10px] font-mono">
                        <strong>CH${String(c.channel).padStart(2, '0')}</strong>
                        <span class="font-sans">${escapeHtml(c.name)}</span>
                        ${c.camera_ip ? `<span class="text-slate-400">(${escapeHtml(c.camera_ip)})</span>` : ''}
                    </span>`
                ).join('');
                return `
                    <div class="space-y-1.5">
                        <div class="text-xs">
                            <strong class="text-white">${escapeHtml(n.name)}</strong> —
                            <span class="text-rose-400 font-bold">${n.offline} Offline</span> •
                            <span class="text-emerald-400 font-semibold">${n.online} Online</span>
                        </div>
                        <div class="flex flex-wrap gap-1.5">${chips}</div>
                    </div>
                `;
            }).join('')
            : `<div class="text-sm ink-online"><i class="ph ph-check-circle mr-1.5"></i>Tất cả ${entry.totals?.nvr_online || 0} đầu ghi ổn định — <strong>${entry.totals?.online || 0} camera Online</strong>, 0 Offline.</div>`;

        return `
            <div class="rounded-xl border ${entry.has_issues ? 'border-rose-500/40 bg-rose-950/10' : 'border-slate-800 bg-slate-900/40'} p-3.5 space-y-2">
                <div class="flex flex-wrap items-center justify-between gap-2 text-xs pb-2 border-b border-slate-800/70">
                    <div class="flex items-center space-x-2">
                        <span class="font-mono font-bold text-slate-200">${ts}</span>
                        <span class="px-1.5 py-0.5 rounded bg-slate-800 text-slate-400 text-[10px] font-mono">${entry.scan_type === 'single' ? 'Quét riêng' : 'Quét tất cả'}</span>
                        <span class="text-[10px] font-mono text-slate-500">${sec}s</span>
                    </div>
                    <div class="font-mono text-[11px] flex items-center space-x-2">
                        <span class="text-emerald-400 font-bold">${entry.totals?.online || 0} On</span>
                        <span class="${(entry.totals?.offline || 0) > 0 ? 'text-rose-400 font-bold' : 'text-slate-500'}">${entry.totals?.offline || 0} Off</span>
                    </div>
                </div>
                ${bodyHtml}
            </div>
        `;
    }).join('');
}

function exportCameraHistoryCsv() {
    const rows = _extractHistoryLostRows();
    if (rows.length === 0) {
        showToast('Không có dữ liệu camera mất tín hiệu trong lịch sử đang lọc để xuất.', 'warning');
        return;
    }
    const headers = ['STT', 'Đầu ghi NVR', 'Kênh', 'Tên Camera', 'IP Camera', 'Thời gian ghi nhận'];
    const dataRows = rows.map((r, i) => [i + 1, r.nvr_name, r.channel, r.camera_name, r.camera_ip, r.time]);
    const ts = new Date().toISOString().slice(0, 19).replace(/[:T]/g, '-');
    _downloadCsvFile(`lich_su_mat_camera_${ts}.csv`, headers, dataRows);
    showToast(`Đã xuất ${rows.length} dòng lịch sử mất camera ra CSV!`);
}

async function clearAllCameraHistory() {
    if (!hasRole([ROLES.SUPER_ADMIN, ROLES.ADMIN])) return;
    const isLight = document.documentElement.classList.contains('light');
    const confirm = await Swal.fire({
        title: 'Xóa toàn bộ lịch sử quét?',
        text: 'Hành động này sẽ xóa hết các bản ghi lịch sử quét camera đã lưu.',
        icon: 'warning',
        showCancelButton: true,
        confirmButtonColor: '#f43f5e',
        cancelButtonColor: isLight ? '#64748b' : '#272b36',
        confirmButtonText: 'Xóa tất cả',
        cancelButtonText: 'Hủy',
        background: isLight ? '#ffffff' : '#101216',
        color: isLight ? '#111317' : '#f4f4f6',
    });
    if (!confirm.isConfirmed) return;
    try {
        await apiRequest('/cameras/history', 'DELETE');
        showToast('Đã xóa toàn bộ lịch sử quét camera.');
        await loadCameraHistoryData();
    } catch (err) {
        showToast(`Lỗi xóa lịch sử: ${err.message}`, 'error');
    }
}
