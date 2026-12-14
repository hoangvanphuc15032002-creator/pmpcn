/**
 * Enterprise NVR Management System - Audit Logs & Alerts Module
 */

const LogsState = {
    page: 1,
    pageSize: 20,
    total: 0,
    totalPages: 1,
    searchTimer: null,
};

async function loadLogsData(showLoading = true, resetPage = false) {
    if (!hasRole([ROLES.SUPER_ADMIN, ROLES.ADMIN, ROLES.MANAGER])) return;
    if (resetPage) LogsState.page = 1;

    const tbody = document.getElementById('logsTableBody');
    if (showLoading && tbody) {
        tbody.innerHTML = `
            <tr>
                <td colspan="8" class="table-state-cell">
                    <i class="ph ph-spinner-gap animate-spin text-2xl ink-brand mb-2 block"></i>
                    <p class="text-sm ink-secondary">Đang tải nhật ký hệ thống...</p>
                </td>
            </tr>
        `;
    }

    try {
        const severity = document.getElementById('logSeverityFilter')?.value || '';
        const eventType = document.getElementById('logTypeFilter')?.value || '';
        const isResolved = document.getElementById('logResolvedFilter')?.value || '';
        const searchVal = (document.getElementById('logSearchInput')?.value || '').trim();

        let query = `/dashboard/events/paged?page=${LogsState.page}&page_size=${LogsState.pageSize}`;
        if (severity) query += `&severity=${encodeURIComponent(severity)}`;
        if (eventType) query += `&event_type=${encodeURIComponent(eventType)}`;
        if (isResolved !== '') query += `&is_resolved=${encodeURIComponent(isResolved)}`;
        if (searchVal) query += `&search=${encodeURIComponent(searchVal)}`;

        const data = await apiRequest(query);
        const items = Array.isArray(data) ? data : (data.items || []);
        AppState.logs = items;
        LogsState.page = data.page || 1;
        LogsState.pageSize = data.page_size || LogsState.pageSize;
        LogsState.total = data.total ?? items.length;
        LogsState.totalPages = data.total_pages || 1;

        renderLogsTable(items);
        renderPaginationBar('logsPaginationBar', {
            page: LogsState.page,
            pageSize: LogsState.pageSize,
            total: LogsState.total,
            totalPages: LogsState.totalPages,
            itemLabel: 'sự kiện nhật ký',
            pageSizeOptions: [10, 20, 50, 100],
            onPageChange: (nextPage) => {
                LogsState.page = nextPage;
                loadLogsData(false, false);
            },
            onPageSizeChange: (nextSize) => {
                LogsState.pageSize = nextSize;
                LogsState.page = 1;
                loadLogsData(false, false);
            },
        });
    } catch (err) {
        renderPaginationBar('logsPaginationBar', { total: 0 });
        if (tbody) {
            tbody.innerHTML = `
                <tr>
                    <td colspan="8" class="table-state-cell ink-error">
                        <p class="text-sm">Lỗi tải nhật ký: ${escapeHtml(err.message)}</p>
                    </td>
                </tr>
            `;
        }
    }
}

function filterLogsList() {
    clearTimeout(LogsState.searchTimer);
    LogsState.searchTimer = setTimeout(() => {
        loadLogsData(false, true);
    }, 250);
}

function renderLogsTable(logs) {
    const tbody = document.getElementById('logsTableBody');
    if (!tbody) return;

    if (!logs || logs.length === 0) {
        tbody.innerHTML = `
            <tr>
                <td colspan="8" class="table-state-cell">
                    Không tìm thấy bản ghi nhật ký nào phù hợp.
                </td>
            </tr>
        `;
        return;
    }

    tbody.innerHTML = logs.map(log => {
        let sevBadge = '<span class="badge badge-info">INFO</span>';
        if (log.severity === 'CRITICAL') sevBadge = '<span class="badge badge-offline">CRITICAL</span>';
        else if (log.severity === 'WARNING') sevBadge = '<span class="badge badge-warning">WARNING</span>';

        const resolvedBadge = log.is_resolved
            ? `<span class="badge badge-online"><i class="ph ph-check-circle text-sm"></i>Đã xử lý</span>`
            : `<span class="badge badge-warning"><i class="ph ph-clock text-sm"></i>Chờ xử lý</span>`;

        let resolveBtn = '';
        if (!log.is_resolved && hasRole([ROLES.SUPER_ADMIN, ROLES.ADMIN, ROLES.MANAGER])) {
            resolveBtn = `
                <button type="button" onclick="resolveAlert(${log.id})" class="btn btn-secondary btn-sm" title="Đánh dấu đã giải quyết">
                    <i class="ph ph-check text-sm ink-online"></i>
                    <span>Xử lý</span>
                </button>
            `;
        }

        return `
            <tr class="${log.severity === 'CRITICAL' && !log.is_resolved ? 'row-fault' : ''}">
                <td class="font-mono text-[13px] ink-muted">#${log.id}</td>
                <td class="font-mono text-[13px] ink-secondary whitespace-nowrap">${formatDate(log.created_at)}</td>
                <td class="font-semibold ink-primary whitespace-nowrap">${escapeHtml(log.nvr_name || 'Hệ thống')}</td>
                <td>${sevBadge}</td>
                <td class="font-mono text-[13px] font-semibold ink-primary whitespace-nowrap">${escapeHtml(log.event_type || '')}</td>
                <td class="ink-secondary max-w-md truncate" title="${escapeHtml(log.message)}">${escapeHtml(log.message)}</td>
                <td>${resolvedBadge}</td>
                <td class="text-right whitespace-nowrap">${resolveBtn}</td>
            </tr>
        `;
    }).join('');
}

async function resolveAlert(logId) {
    try {
        await apiRequest(`/dashboard/events/${logId}/resolve`, { method: 'PATCH' });
        showToast('Đã đánh dấu cảnh báo được xử lý');
        loadLogsData(false);
    } catch (err) {
        const isLight = document.documentElement.classList.contains('light');
        Swal.fire({ icon: 'error', title: 'Lỗi', text: err.message, background: isLight ? '#ffffff' : '#101216', color: isLight ? '#111317' : '#f4f4f6' });
    }
}

