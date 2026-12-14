/**
 * Enterprise NVR Management System - Utilities & Formatters
 */

function escapeHtml(str) {
    if (!str) return '';
    return String(str)
        .replace(/&/g, '&amp;')
        .replace(/</g, '&lt;')
        .replace(/>/g, '&gt;')
        .replace(/"/g, '&quot;')
        .replace(/'/g, '&#039;');
}

function formatBytes(bytes, decimals = 2) {
    if (bytes === null || bytes === undefined || isNaN(bytes) || bytes <= 0) return '0 B';
    if (bytes >= 1e12) {
        return (bytes / 1e12).toFixed(decimals) + ' TB';
    } else if (bytes >= 1e9) {
        return (bytes / 1e9).toFixed(decimals) + ' GB';
    } else if (bytes >= 1e6) {
        return (bytes / 1e6).toFixed(decimals) + ' MB';
    }
    return bytes + ' B';
}

/**
 * Format storage drive according to Dahua HDD Manager standard:
 * Device Name: HDD1, Operation: Read-Write, Status: Disk Normal, Free/Total Space: 1658.53G/11047.32G
 */
function parseDahuaDrive(d, diskIdx = 0) {
    const devName = d.device_name || `HDD${diskIdx + 1}`;
    const op = d.operation || 'Read-Write';
    const totalBytes = Number(d.total_bytes) || 0;
    const usedBytes = Number(d.used_bytes) || 0;
    const freeBytes = Number(d.free_bytes) || Math.max(0, totalBytes - usedBytes);

    const totG = totalBytes > 0 ? (totalBytes / (1024 ** 3)).toFixed(2) : '0.00';
    const freeG = totalBytes > 0 ? (freeBytes / (1024 ** 3)).toFixed(2) : '0.00';
    const usedG = totalBytes > 0 ? (usedBytes / (1024 ** 3)).toFixed(2) : '0.00';
    const freeTotalSpace = d.free_total_space || `${freeG}G/${totG}G`;

    const isErr = d.is_error || (d.state && !['normal', 'ok', 'success', 'idle', 'busy', 'sleeping'].includes(d.state.toLowerCase()));
    const statusText = d.status_text || (isErr ? `Disk ${d.state || 'Error'}` : 'Disk Normal');

    const pctUsed = totalBytes > 0 ? Math.min(100, Math.round((usedBytes / totalBytes) * 1000) / 10) : 0;

    return {
        devName,
        path: d.path || d.name || '',
        op,
        statusText,
        isErr,
        freeTotalSpace,
        totG,
        freeG,
        usedG,
        pctUsed,
        partitions: Array.isArray(d.partitions) ? d.partitions : []
    };
}

function parseServerDate(isoStr) {
    if (!isoStr) return null;
    if (isoStr instanceof Date) return isNaN(isoStr.getTime()) ? null : isoStr;
    let s = String(isoStr).trim();
    if (!s) return null;
    // Backend stores timestamps in UTC; SQLite strips tzinfo when returning naive strings.
    // Append 'Z' when timezone suffix is absent so browser converts accurately to local GMT+7.
    if (/^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(:\d{2}(\.\d+)?)?$/.test(s)) {
        s = s.replace(' ', 'T') + 'Z';
    }
    const d = new Date(s);
    return isNaN(d.getTime()) ? null : d;
}

function formatDate(isoStr) {
    if (!isoStr) return '--:--:--';
    try {
        const d = parseServerDate(isoStr);
        if (!d) return String(isoStr);
        return d.toLocaleString('vi-VN', {
            hour: '2-digit',
            minute: '2-digit',
            second: '2-digit',
            day: '2-digit',
            month: '2-digit',
            year: 'numeric',
            hour12: false
        });
    } catch {
        return isoStr;
    }
}

function showToast(title, icon = 'success') {
    const isDark = document.documentElement.classList.contains('dark');
    Swal.fire({
        toast: true,
        position: 'top-end',
        icon: icon,
        title: title,
        showConfirmButton: false,
        timer: 2800,
        background: isDark ? '#1e293b' : '#ffffff',
        color: isDark ? '#f8fafc' : '#0f172a',
    });
}

window.__paginationHandlers = window.__paginationHandlers || {};

function _handlePaginationPage(containerId, page) {
    const h = window.__paginationHandlers[containerId];
    if (h && typeof h.onPageChange === 'function') {
        h.onPageChange(page);
    }
}

function _handlePaginationSize(containerId, sizeVal) {
    const h = window.__paginationHandlers[containerId];
    const parsed = parseInt(sizeVal, 10);
    if (h && typeof h.onPageSizeChange === 'function' && Number.isFinite(parsed) && parsed > 0) {
        h.onPageSizeChange(parsed);
    }
}

/**
 * Render a reusable enterprise pagination bar into containerId.
 * Supports dark & light themes, page-size selector, smart ellipsis, and range summary.
 */
function renderPaginationBar(containerId, opts = {}) {
    const el = document.getElementById(containerId);
    if (!el) return;

    const total = Math.max(0, Number(opts.total) || 0);
    const pageSize = Math.max(1, Number(opts.pageSize) || 20);
    const totalPages = Math.max(1, Number(opts.totalPages) || Math.ceil(total / pageSize) || 1);
    const page = Math.min(Math.max(1, Number(opts.page) || 1), totalPages);
    const itemLabel = opts.itemLabel || 'bản ghi';
    const pageSizeOptions = Array.isArray(opts.pageSizeOptions) && opts.pageSizeOptions.length
        ? opts.pageSizeOptions
        : [10, 20, 50, 100];

    if (total === 0) {
        el.innerHTML = '';
        return;
    }

    window.__paginationHandlers[containerId] = {
        onPageChange: opts.onPageChange,
        onPageSizeChange: opts.onPageSizeChange,
    };

    const startIdx = (page - 1) * pageSize + 1;
    const endIdx = Math.min(total, page * pageSize);

    // Build compact page list with ellipsis
    const pages = [];
    if (totalPages <= 7) {
        for (let i = 1; i <= totalPages; i++) pages.push(i);
    } else {
        pages.push(1);
        if (page > 3) pages.push('...');
        const start = Math.max(2, page - 1);
        const end = Math.min(totalPages - 1, page + 1);
        for (let i = start; i <= end; i++) pages.push(i);
        if (page < totalPages - 2) pages.push('...');
        pages.push(totalPages);
    }

    const sizeOptionsHtml = pageSizeOptions.map(sz =>
        `<option value="${sz}" ${sz === pageSize ? 'selected' : ''}>${sz}</option>`
    ).join('');

    const pageButtonsHtml = pages.map(p => {
        if (p === '...') {
            return `<span class="px-1.5 ink-muted font-mono text-sm select-none">…</span>`;
        }
        if (p === page) {
            return `<button type="button" class="pagination-btn active" aria-current="page">${p}</button>`;
        }
        return `<button type="button" onclick="_handlePaginationPage('${containerId}', ${p})" class="pagination-btn">${p}</button>`;
    }).join('');

    const showNav = totalPages > 1;
    const prevDisabled = page <= 1;
    const nextDisabled = page >= totalPages;

    el.innerHTML = `
        <div class="pagination-bar">
            <div class="flex flex-wrap items-center gap-4">
                <span>
                    Hiển thị <strong class="ink-primary font-mono">${startIdx.toLocaleString('vi-VN')}–${endIdx.toLocaleString('vi-VN')}</strong>
                    trên <strong class="ink-primary font-mono">${total.toLocaleString('vi-VN')}</strong> ${escapeHtml(itemLabel)}
                </span>
                ${typeof opts.onPageSizeChange === 'function' ? `
                    <label class="inline-flex items-center gap-2 text-sm">
                        <span>Hiển thị:</span>
                        <select onchange="_handlePaginationSize('${containerId}', this.value)" class="form-input input-sm w-20 font-mono">
                            ${sizeOptionsHtml}
                        </select>
                    </label>
                ` : ''}
            </div>
            ${showNav ? `
                <div class="flex items-center gap-1.5">
                    <button type="button" ${prevDisabled ? 'disabled' : `onclick="_handlePaginationPage('${containerId}', 1)"`} class="pagination-btn" title="Trang đầu">
                        <i class="ph ph-caret-double-left text-sm"></i>
                    </button>
                    <button type="button" ${prevDisabled ? 'disabled' : `onclick="_handlePaginationPage('${containerId}', ${page - 1})"`} class="pagination-btn" title="Trang trước">
                        <i class="ph ph-caret-left text-sm"></i>
                    </button>
                    ${pageButtonsHtml}
                    <button type="button" ${nextDisabled ? 'disabled' : `onclick="_handlePaginationPage('${containerId}', ${page + 1})"`} class="pagination-btn" title="Trang sau">
                        <i class="ph ph-caret-right text-sm"></i>
                    </button>
                    <button type="button" ${nextDisabled ? 'disabled' : `onclick="_handlePaginationPage('${containerId}', ${totalPages})"`} class="pagination-btn" title="Trang cuối">
                        <i class="ph ph-caret-double-right text-sm"></i>
                    </button>
                </div>
            ` : `
                <span class="text-caption font-mono">Trang 1 / 1</span>
            `}
        </div>
    `;
}
