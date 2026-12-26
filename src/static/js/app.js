/**
 * Enterprise NVR Management System - Master Orchestrator
 */

document.addEventListener('DOMContentLoaded', async () => {
    // 0. Mount all modular HTML views and components via ViewRouter
    await ViewRouter.init();

    // 0.1 Initialize Theme, Seasonal Appearance & Sidebar preference
    initTheme();
    initSidebarState();
    await loadGlobalAppearance(true);

    // 1. Check existing session
    if (AppState.token) {
        try {
            const user = await apiRequest('/auth/me');
            AppState.currentUser = user;
            showAppView();
            if (typeof startSessionKeepAlive === 'function') {
                startSessionKeepAlive();
            }
            if (typeof initRealtimeEventStream === 'function') {
                initRealtimeEventStream();
            }
            if (typeof loadPollingSettings === 'function') {
                loadPollingSettings();
            }
            if (user.role === ROLES.USER) {
                switchTab('nvrs');
            } else {
                switchTab('dashboard');
            }
        } catch (err) {
            console.warn('Session verification failed:', err);
            clearSession();
        }
    } else {
        showAuthView();
    }

    // 2. Setup Auto-Refresh (30s) & Countdown
    startAutoRefresh();

    // 3. Attach Form Listeners
    const formLogin = document.getElementById('formLogin');
    if (formLogin) formLogin.addEventListener('submit', handleLoginSubmit);

    const formNvr = document.getElementById('formNvr');
    if (formNvr) formNvr.addEventListener('submit', handleNvrFormSubmit);

    const formUser = document.getElementById('formUser');
    if (formUser) formUser.addEventListener('submit', handleUserFormSubmit);

    // 4. Keyboard Shortcuts: Ctrl+B to toggle sidebar
    document.addEventListener('keydown', (e) => {
        if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'b') {
            e.preventDefault();
            toggleSidebar();
        }
    });
});

function switchTab(tabId) {
    if (!AppState.currentUser) return;

    // RBAC Check for Restricted Tabs
    if (tabId === 'dashboard' && !hasRole([ROLES.SUPER_ADMIN, ROLES.ADMIN, ROLES.MANAGER])) {
        tabId = 'nvrs';
    }
    if (tabId === 'logs' && !hasRole([ROLES.SUPER_ADMIN, ROLES.ADMIN, ROLES.MANAGER])) {
        tabId = 'nvrs';
    }
    if (tabId === 'shifts' && !hasRole([ROLES.SUPER_ADMIN, ROLES.ADMIN, ROLES.MANAGER])) {
        tabId = 'nvrs';
    }
    if (tabId === 'settings' && !hasRole([ROLES.SUPER_ADMIN, ROLES.ADMIN])) {
        tabId = 'nvrs';
    }
    if (tabId === 'appearance' && !hasRole([ROLES.SUPER_ADMIN, ROLES.ADMIN])) {
        tabId = 'nvrs';
    }
    if (tabId === 'users' && !hasRole([ROLES.SUPER_ADMIN])) {
        tabId = 'nvrs';
    }

    AppState.currentTab = tabId;

    // 1. Update Navigation Links in Sidebar & Mobile Bottom Dock
    document.querySelectorAll('.nav-link').forEach(link => {
        if (link.dataset.tab === tabId) {
            link.classList.add('active');
        } else {
            link.classList.remove('active');
        }
    });
    document.querySelectorAll('.mobile-dock-btn[data-mobile-tab]').forEach(btn => {
        btn.classList.toggle('active', btn.dataset.mobileTab === tabId);
    });
    closeMobileSidebar();

    // 2. Update Tab Panels
    document.querySelectorAll('.tab-content').forEach(pane => {
        pane.classList.remove('active');
    });
    const targetPane = document.getElementById(`tabPane-${tabId}`);
    if (targetPane) {
        targetPane.classList.add('active');
    }

    // 3. Update Top Header Context Breadcrumb (Main H1 lives inside each page view)
    const headerTitle = document.getElementById('topbarTitle');
    const headerSub = document.getElementById('topbarSubtitle');
    if (tabId === 'dashboard') {
        if (headerTitle) headerTitle.textContent = 'Tổng Quan Hệ Thống';
        if (headerSub) headerSub.textContent = 'Giám sát';
        loadDashboardData(false);
    } else if (tabId === 'nvrs') {
        if (headerTitle) headerTitle.textContent = 'Thiết Bị Đầu Ghi NVR';
        if (headerSub) headerSub.textContent = 'Giám sát';
        loadNvrsList(false);
    } else if (tabId === 'cameras') {
        if (headerTitle) headerTitle.textContent = 'Giám Sát Camera';
        if (headerSub) headerSub.textContent = 'Giám sát';
        if (typeof loadCameraMonitorOverview === 'function') {
            loadCameraMonitorOverview(false);
        }
    } else if (tabId === 'shifts') {
        if (headerTitle) headerTitle.textContent = 'Kiểm Tra Ca Trực';
        if (headerSub) headerSub.textContent = 'Vận hành';
        loadShiftTableData();
    } else if (tabId === 'logs') {
        if (headerTitle) headerTitle.textContent = 'Nhật Ký & Cảnh Báo';
        if (headerSub) headerSub.textContent = 'Vận hành';
        loadLogsData(false);
    } else if (tabId === 'settings') {
        if (headerTitle) headerTitle.textContent = 'Telegram, Google Sheets & Quét Nền';
        if (headerSub) headerSub.textContent = 'Hệ thống';
        loadTelegramSettingsData();
    } else if (tabId === 'appearance') {
        if (headerTitle) headerTitle.textContent = 'Giao Diện & Chủ Đề';
        if (headerSub) headerSub.textContent = 'Hệ thống';
        loadAppearanceSettingsView(false);
    } else if (tabId === 'users') {
        if (headerTitle) headerTitle.textContent = 'Quản Trị Người Dùng';
        if (headerSub) headerSub.textContent = 'Hệ thống';
        loadUsersData(false);
    }
}

function refreshCurrentTab(showLoading = true) {
    if (AppState.currentTab === 'dashboard') {
        loadDashboardData(showLoading);
    } else if (AppState.currentTab === 'nvrs') {
        loadNvrsList(showLoading);
    } else if (AppState.currentTab === 'cameras') {
        if (typeof loadCameraMonitorOverview === 'function') {
            loadCameraMonitorOverview(showLoading);
        }
    } else if (AppState.currentTab === 'shifts') {
        loadShiftTableData();
    } else if (AppState.currentTab === 'logs') {
        loadLogsData(showLoading);
    } else if (AppState.currentTab === 'settings') {
        loadTelegramSettingsData();
    } else if (AppState.currentTab === 'appearance') {
        loadAppearanceSettingsView(false);
    } else if (AppState.currentTab === 'users') {
        loadUsersData(showLoading);
    }
    // Keep TV Wallboards & workstations synced with global seasonal theme changes automatically
    if (!showLoading && AppState.currentTab !== 'appearance') {
        syncGlobalAppearanceSilently();
    }
    AppState.countdownSeconds = AppState.autoRefreshSeconds || 30;
}

function startAutoRefresh() {
    if (AppState.autoRefreshInterval) clearInterval(AppState.autoRefreshInterval);
    if (AppState.countdownInterval) clearInterval(AppState.countdownInterval);

    AppState.autoRefreshSeconds = AppState.autoRefreshSeconds || 30;
    AppState.countdownSeconds = AppState.autoRefreshSeconds;

    AppState.countdownInterval = setInterval(() => {
        const clockEl = document.getElementById('topbarClock');
        if (clockEl) {
            clockEl.textContent = new Date().toLocaleTimeString('vi-VN', { hour12: false });
        }
        if (AppState.token && AppState.currentUser) {
            AppState.countdownSeconds--;
            const timerEl = document.getElementById('countdownTimer');
            if (timerEl) timerEl.textContent = `${Math.max(0, AppState.countdownSeconds)}s`;

            if (AppState.countdownSeconds <= 0) {
                AppState.countdownSeconds = AppState.autoRefreshSeconds || 30;
                refreshCurrentTab(false); // Silent background auto-refresh: zero flicker, zero chart reloading
            }
        }
    }, 1000);
}

// =============================================================================
// Theme (Light / Dark) & Sidebar Collapsing Functions
// =============================================================================

function initTheme() {
    // Enterprise Light-First default for 8-hour office ergonomics; preserves explicit user toggle
    const savedTheme = localStorage.getItem('nvr_ui_theme_v2') || 'light';
    applyTheme(savedTheme, false);
}

function toggleTheme() {
    const isDark = document.documentElement.classList.contains('dark');
    const newTheme = isDark ? 'light' : 'dark';
    applyTheme(newTheme, true);
}

function applyTheme(theme, rerenderCharts = true) {
    const html = document.documentElement;
    const isDark = theme === 'dark';

    if (isDark) {
        html.classList.remove('light');
        html.classList.add('dark');
    } else {
        html.classList.remove('dark');
        html.classList.add('light');
    }

    // Sync both Topbar and Wallboard segmented theme controls
    const lightBtns = [
        document.getElementById('btnThemeLight'),
        document.getElementById('btnWallboardThemeLight'),
    ];
    const darkBtns = [
        document.getElementById('btnThemeDark'),
        document.getElementById('btnWallboardThemeDark'),
    ];
    lightBtns.forEach(btn => {
        if (btn) btn.classList.toggle('active', !isDark);
    });
    darkBtns.forEach(btn => {
        if (btn) btn.classList.toggle('active', isDark);
    });

    localStorage.setItem('nvr_ui_theme_v2', isDark ? 'dark' : 'light');

    if (rerenderCharts && AppState.currentTab === 'dashboard' && AppState.dashboardStats) {
        const items = AppState.dashboardStats.nvr_storage_breakdown || AppState.nvrs;
        if (typeof renderWallboardTelemetryHud === 'function') {
            renderWallboardTelemetryHud(AppState.dashboardStats, items);
        }
        if (typeof renderDashboardNvrStorage === 'function') {
            renderDashboardNvrStorage(items);
        }
    }
}

function initSidebarState() {
    const isCollapsed = localStorage.getItem('nvr_sidebar_collapsed') === 'true';
    if (isCollapsed) {
        document.body.classList.add('sidebar-collapsed');
        const icon = document.getElementById('sidebarToggleIcon');
        if (icon) icon.className = 'ph ph-sidebar-simple text-base ink-brand';
    }
}

function toggleSidebar() {
    const isCollapsed = document.body.classList.toggle('sidebar-collapsed');
    const icon = document.getElementById('sidebarToggleIcon');
    if (icon) {
        icon.className = isCollapsed
            ? 'ph ph-sidebar-simple text-base ink-brand'
            : 'ph ph-sidebar-simple text-base';
    }
    localStorage.setItem('nvr_sidebar_collapsed', isCollapsed ? 'true' : 'false');
}

function openMobileSidebar() {
    document.body.classList.add('mobile-sidebar-open');
}

function closeMobileSidebar() {
    document.body.classList.remove('mobile-sidebar-open');
}

// =============================================================================
// Global Seasonal Theme & Appearance Engine (Default Enterprise / Tết Đinh Mùi 2027)
// =============================================================================
const DEFAULT_APPEARANCE_CFG = {
    theme_id: 'default',
    show_banner: true,
    show_petals: true,
    show_decorations: true,
    apply_wallboard: true,
    greeting_text: 'Chúc Mừng Năm Mới – An Khang Thịnh Vượng · Xuân Đinh Mùi 2027',
    default_color_mode: 'user',
};

const AppearanceState = {
    saved: { ...DEFAULT_APPEARANCE_CFG },
    draft: { ...DEFAULT_APPEARANCE_CFG },
    isPreviewDirty: false,
    bannerDismissed: false,
    lastSyncMs: 0,
};

function _computeTet2027CountdownLabel() {
    const now = new Date();
    const todayLocal = new Date(now.getFullYear(), now.getMonth(), now.getDate());
    const tetDay = new Date(2027, 1, 6); // Mùng 1 Tết Đinh Mùi: 06/02/2027
    const diffDays = Math.round((tetDay.getTime() - todayLocal.getTime()) / (24 * 3600 * 1000));
    if (diffDays > 1) return `Còn ${diffDays} ngày đến Tết Đinh Mùi`;
    if (diffDays === 1) return 'Đêm Giao Thừa · Mai Mùng 1 Tết!';
    if (diffDays <= 0 && diffDays >= -6) return `Mùng ${1 - diffDays} Tết · Chúc Mừng Năm Mới 2027!`;
    return 'Xuân Đinh Mùi 2027 · Vạn Sự Như Ý';
}

/**
 * Reusable Tết Nguyên Đán Visual Component Factory
 * Palette: Đỏ Tết #B82025 · Đỏ Trầm #801C24 · Vàng Kim #D9AE55 · Vàng Nhạt #F5E6BD
 *          Kem Ấm #FFF9EF · Trắng #FFFFFF · Xanh Lá #456B4B
 * Lazily mounted only when tet_2027 is active (zero DOM/CPU cost in default theme).
 */
const TetDecorations = {
    blossomIcon(kind) {
        if (kind === 'dao_full') {
            return `<svg viewBox="0 0 36 36" fill="none">
                <g transform="translate(18 18)">
                    <ellipse cx="0" cy="-9" rx="5" ry="7.6" fill="#F7B2BD" stroke="#E07C8D" stroke-width="0.7"/>
                    <ellipse cx="0" cy="-9" rx="5" ry="7.6" fill="#FCE0E5" stroke="#E07C8D" stroke-width="0.7" transform="rotate(72)"/>
                    <ellipse cx="0" cy="-9" rx="5" ry="7.6" fill="#F7B2BD" stroke="#E07C8D" stroke-width="0.7" transform="rotate(144)"/>
                    <ellipse cx="0" cy="-9" rx="5" ry="7.6" fill="#FCE0E5" stroke="#E07C8D" stroke-width="0.7" transform="rotate(216)"/>
                    <ellipse cx="0" cy="-9" rx="5" ry="7.6" fill="#F7B2BD" stroke="#E07C8D" stroke-width="0.7" transform="rotate(288)"/>
                    <circle r="3.2" fill="#D9AE55"/>
                    <circle r="1.4" fill="#FFF9EF"/>
                </g>
            </svg>`;
        }
        if (kind === 'mai_full') {
            return `<svg viewBox="0 0 36 36" fill="none">
                <g transform="translate(18 18)">
                    <ellipse cx="0" cy="-9" rx="5" ry="7.5" fill="#D9AE55" stroke="#B88A32" stroke-width="0.7"/>
                    <ellipse cx="0" cy="-9" rx="5" ry="7.5" fill="#F5E6BD" stroke="#B88A32" stroke-width="0.7" transform="rotate(72)"/>
                    <ellipse cx="0" cy="-9" rx="5" ry="7.5" fill="#D9AE55" stroke="#B88A32" stroke-width="0.7" transform="rotate(144)"/>
                    <ellipse cx="0" cy="-9" rx="5" ry="7.5" fill="#F5E6BD" stroke="#B88A32" stroke-width="0.7" transform="rotate(216)"/>
                    <ellipse cx="0" cy="-9" rx="5" ry="7.5" fill="#D9AE55" stroke="#B88A32" stroke-width="0.7" transform="rotate(288)"/>
                    <circle r="3" fill="#B82025"/>
                    <circle r="1.3" fill="#F5E6BD"/>
                </g>
            </svg>`;
        }
        if (kind === 'mai_petal') {
            return `<svg viewBox="0 0 24 24" fill="none">
                <path d="M12 2.5C16.5 5.6 19 11.4 15.6 18C14 20.8 10 20.8 8.4 18C5 11.4 7.5 5.6 12 2.5Z" fill="#F5E6BD" stroke="#D9AE55" stroke-width="0.9"/>
            </svg>`;
        }
        return `<svg viewBox="0 0 24 24" fill="none">
            <path d="M12 2.5C16.8 5.8 19.2 11.6 15.8 18.2C14.1 21 9.9 21 8.2 18.2C4.8 11.6 7.2 5.8 12 2.5Z" fill="#F7B2BD" stroke="#E07C8D" stroke-width="0.85"/>
        </svg>`;
    },

    renderPeachBranchLeft() {
        return `
        <div class="tet-corner-branch-left">
            <svg viewBox="0 0 240 180" fill="none" xmlns="http://www.w3.org/2000/svg" class="w-full h-full">
                <!-- Refined Lacquer Wood Branch -->
                <path d="M-8 14C34 26 76 42 126 50C160 56 190 48 220 32" stroke="#6B3429" stroke-width="6" stroke-linecap="round"/>
                <path d="M46 28C72 58 92 90 116 120" stroke="#7A3E32" stroke-width="4.2" stroke-linecap="round"/>
                <path d="M108 47C134 70 152 86 180 94" stroke="#7A3E32" stroke-width="3.2" stroke-linecap="round"/>
                <path d="M18 22C24 58 22 92 10 128" stroke="#6B3429" stroke-width="3.8" stroke-linecap="round"/>
                <!-- Heritage Jade Leaves (#456B4B) -->
                <path d="M90 36C96 24 110 22 114 34C104 39 96 40 90 36Z" fill="#456B4B"/>
                <path d="M158 48C168 38 180 40 180 52C170 55 162 53 158 48Z" fill="#5A8361"/>
                <path d="M76 78C64 82 58 92 66 98C75 94 79 86 76 78Z" fill="#456B4B"/>
                <path d="M138 78C148 72 158 76 156 86C146 88 140 84 138 78Z" fill="#5A8361"/>
                <!-- Art-Directed Peach Blossoms (Hoa Đào Hồng Phai Nhụy Vàng Kim) -->
                <g transform="translate(52 34) scale(0.94)">
                    <ellipse cy="-9" rx="5.2" ry="7.8" fill="#F7B2BD"/><ellipse cy="-9" rx="5.2" ry="7.8" fill="#FCE0E5" transform="rotate(72)"/>
                    <ellipse cy="-9" rx="5.2" ry="7.8" fill="#F7B2BD" transform="rotate(144)"/><ellipse cy="-9" rx="5.2" ry="7.8" fill="#FCE0E5" transform="rotate(216)"/>
                    <ellipse cy="-9" rx="5.2" ry="7.8" fill="#F7B2BD" transform="rotate(288)"/><circle r="3.4" fill="#D9AE55"/><circle r="1.4" fill="#FFF9EF"/>
                </g>
                <g transform="translate(122 50) scale(1.08)">
                    <ellipse cy="-9" rx="5.2" ry="7.8" fill="#EC8A9A"/><ellipse cy="-9" rx="5.2" ry="7.8" fill="#F7B2BD" transform="rotate(72)"/>
                    <ellipse cy="-9" rx="5.2" ry="7.8" fill="#EC8A9A" transform="rotate(144)"/><ellipse cy="-9" rx="5.2" ry="7.8" fill="#F7B2BD" transform="rotate(216)"/>
                    <ellipse cy="-9" rx="5.2" ry="7.8" fill="#EC8A9A" transform="rotate(288)"/><circle r="3.6" fill="#D9AE55"/><circle r="1.5" fill="#FFF9EF"/>
                </g>
                <g transform="translate(192 40) scale(0.86)">
                    <ellipse cy="-9" rx="5.2" ry="7.8" fill="#FCE0E5"/><ellipse cy="-9" rx="5.2" ry="7.8" fill="#F7B2BD" transform="rotate(72)"/>
                    <ellipse cy="-9" rx="5.2" ry="7.8" fill="#FCE0E5" transform="rotate(144)"/><ellipse cy="-9" rx="5.2" ry="7.8" fill="#F7B2BD" transform="rotate(216)"/>
                    <ellipse cy="-9" rx="5.2" ry="7.8" fill="#FCE0E5" transform="rotate(288)"/><circle r="3.2" fill="#D9AE55"/>
                </g>
                <g transform="translate(94 94) scale(0.88)">
                    <ellipse cy="-9" rx="5.2" ry="7.8" fill="#F7B2BD"/><ellipse cy="-9" rx="5.2" ry="7.8" fill="#FCE0E5" transform="rotate(72)"/>
                    <ellipse cy="-9" rx="5.2" ry="7.8" fill="#F7B2BD" transform="rotate(144)"/><ellipse cy="-9" rx="5.2" ry="7.8" fill="#FCE0E5" transform="rotate(216)"/>
                    <ellipse cy="-9" rx="5.2" ry="7.8" fill="#F7B2BD" transform="rotate(288)"/><circle r="3.2" fill="#D9AE55"/>
                </g>
                <g transform="translate(24 86) scale(0.8)">
                    <ellipse cy="-9" rx="5.2" ry="7.8" fill="#EC8A9A"/><ellipse cy="-9" rx="5.2" ry="7.8" fill="#FCE0E5" transform="rotate(72)"/>
                    <ellipse cy="-9" rx="5.2" ry="7.8" fill="#EC8A9A" transform="rotate(144)"/><ellipse cy="-9" rx="5.2" ry="7.8" fill="#FCE0E5" transform="rotate(216)"/>
                    <ellipse cy="-9" rx="5.2" ry="7.8" fill="#EC8A9A" transform="rotate(288)"/><circle r="3" fill="#D9AE55"/>
                </g>
                <circle cx="220" cy="31" r="4.2" fill="#EC8A9A"/>
                <circle cx="118" cy="122" r="4" fill="#F7B2BD"/>
                <circle cx="12" cy="128" r="3.8" fill="#EC8A9A"/>
            </svg>
        </div>`;
    },

    renderApricotBranchRight() {
        return `
        <div class="tet-corner-branch-right">
            <svg viewBox="0 0 250 195" fill="none" xmlns="http://www.w3.org/2000/svg" class="w-full h-full">
                <!-- Refined Wood Branch -->
                <path d="M258 14C214 28 168 42 114 48C78 52 48 44 22 30" stroke="#6B3429" stroke-width="6" stroke-linecap="round"/>
                <path d="M196 28C176 58 158 84 138 104" stroke="#7A3E32" stroke-width="3.8" stroke-linecap="round"/>
                <!-- Swinging Crimson Lantern 1 (Imperial #B82025 & #D9AE55) -->
                <g transform="translate(182 32)">
                    <g class="tet-lantern-swing">
                        <line x1="0" y1="0" x2="0" y2="17" stroke="#D9AE55" stroke-width="2"/>
                        <rect x="-12" y="17" width="24" height="5.5" rx="2" fill="#D9AE55"/>
                        <ellipse cx="0" cy="45" rx="23" ry="25" fill="#B82025" stroke="#D9AE55" stroke-width="1.8"/>
                        <ellipse cx="0" cy="45" rx="12" ry="24" fill="none" stroke="#D9AE55" stroke-width="1.1" opacity="0.8"/>
                        <ellipse cx="0" cy="45" rx="4.5" ry="24" fill="none" stroke="#F5E6BD" stroke-width="0.9" opacity="0.72"/>
                        <circle cx="0" cy="45" r="9.5" fill="#F5E6BD" stroke="#801C24" stroke-width="1.1"/>
                        <text x="0" y="49" text-anchor="middle" font-size="10.2" font-weight="800" fill="#801C24" font-family="serif">Tết</text>
                        <rect x="-10" y="68" width="20" height="5" rx="2" fill="#D9AE55"/>
                        <line x1="0" y1="73" x2="0" y2="94" stroke="#B82025" stroke-width="3.2" stroke-linecap="round"/>
                        <line x1="-4" y1="74" x2="-6" y2="90" stroke="#D9AE55" stroke-width="1.5" stroke-linecap="round"/>
                        <line x1="4" y1="74" x2="6" y2="90" stroke="#D9AE55" stroke-width="1.5" stroke-linecap="round"/>
                    </g>
                </g>
                <!-- Swinging Petite Lantern 2 -->
                <g transform="translate(88 46)">
                    <g class="tet-lantern-swing delayed">
                        <line x1="0" y1="0" x2="0" y2="13" stroke="#D9AE55" stroke-width="1.6"/>
                        <rect x="-8" y="13" width="16" height="4.2" rx="1.5" fill="#D9AE55"/>
                        <ellipse cx="0" cy="33" rx="15" ry="17" fill="#801C24" stroke="#D9AE55" stroke-width="1.5"/>
                        <ellipse cx="0" cy="33" rx="7.5" ry="16" fill="none" stroke="#F5E6BD" stroke-width="0.9" opacity="0.72"/>
                        <rect x="-6.5" y="48" width="13" height="3.8" rx="1.5" fill="#D9AE55"/>
                        <line x1="0" y1="52" x2="0" y2="68" stroke="#B82025" stroke-width="2.4" stroke-linecap="round"/>
                        <line x1="0" y1="52" x2="0" y2="66" stroke="#F5E6BD" stroke-width="1" stroke-linecap="round"/>
                    </g>
                </g>
                <!-- Golden Apricot Blossoms (Hoa Mai Vàng Kim #D9AE55 / #F5E6BD) -->
                <g transform="translate(216 30) scale(0.94)">
                    <ellipse cy="-8.5" rx="5" ry="7.4" fill="#D9AE55"/><ellipse cy="-8.5" rx="5" ry="7.4" fill="#F5E6BD" transform="rotate(72)"/>
                    <ellipse cy="-8.5" rx="5" ry="7.4" fill="#D9AE55" transform="rotate(144)"/><ellipse cy="-8.5" rx="5" ry="7.4" fill="#F5E6BD" transform="rotate(216)"/>
                    <ellipse cy="-8.5" rx="5" ry="7.4" fill="#D9AE55" transform="rotate(288)"/><circle r="3" fill="#B82025"/>
                </g>
                <g transform="translate(132 45) scale(1.04)">
                    <ellipse cy="-8.5" rx="5" ry="7.4" fill="#D9AE55"/><ellipse cy="-8.5" rx="5" ry="7.4" fill="#F5E6BD" transform="rotate(72)"/>
                    <ellipse cy="-8.5" rx="5" ry="7.4" fill="#D9AE55" transform="rotate(144)"/><ellipse cy="-8.5" rx="5" ry="7.4" fill="#F5E6BD" transform="rotate(216)"/>
                    <ellipse cy="-8.5" rx="5" ry="7.4" fill="#D9AE55" transform="rotate(288)"/><circle r="3.2" fill="#801C24"/>
                </g>
                <g transform="translate(52 40) scale(0.84)">
                    <ellipse cy="-8.5" rx="5" ry="7.4" fill="#F5E6BD"/><ellipse cy="-8.5" rx="5" ry="7.4" fill="#D9AE55" transform="rotate(72)"/>
                    <ellipse cy="-8.5" rx="5" ry="7.4" fill="#F5E6BD" transform="rotate(144)"/><ellipse cy="-8.5" rx="5" ry="7.4" fill="#D9AE55" transform="rotate(216)"/>
                    <ellipse cy="-8.5" rx="5" ry="7.4" fill="#F5E6BD" transform="rotate(288)"/><circle r="2.8" fill="#B82025"/>
                </g>
                <g transform="translate(148 92) scale(0.75)">
                    <ellipse cy="-8.5" rx="5" ry="7.4" fill="#D9AE55"/><ellipse cy="-8.5" rx="5" ry="7.4" fill="#F5E6BD" transform="rotate(72)"/>
                    <ellipse cy="-8.5" rx="5" ry="7.4" fill="#D9AE55" transform="rotate(144)"/><ellipse cy="-8.5" rx="5" ry="7.4" fill="#F5E6BD" transform="rotate(216)"/>
                    <ellipse cy="-8.5" rx="5" ry="7.4" fill="#D9AE55" transform="rotate(288)"/><circle r="2.6" fill="#B82025"/>
                </g>
                <circle cx="22" cy="30" r="4.2" fill="#D9AE55"/>
            </svg>
        </div>`;
    },

    renderBanhChungAndLixi() {
        return `
        <div class="tet-corner-banhchung">
            <svg viewBox="0 0 220 144" fill="none" xmlns="http://www.w3.org/2000/svg" class="w-full h-full">
                <!-- Crimson-Gold Lacquer Tray -->
                <ellipse cx="110" cy="126" rx="90" ry="11" fill="#801C24" opacity="0.4"/>
                <ellipse cx="110" cy="122" rx="86" ry="10" fill="#801C24" stroke="#D9AE55" stroke-width="2"/>

                <!-- Floating Red Lucky Envelope (Bao Lì Xì 2027) -->
                <g transform="translate(14 26) rotate(-13)">
                    <g class="tet-lixi-float">
                        <rect x="0" y="0" width="48" height="72" rx="5.5" fill="#B82025" stroke="#D9AE55" stroke-width="2"/>
                        <path d="M0 17Q24 31 48 17" fill="#801C24" stroke="#D9AE55" stroke-width="1.4"/>
                        <circle cx="24" cy="41" r="11.5" fill="#F5E6BD" stroke="#D9AE55" stroke-width="1.3"/>
                        <text x="24" y="44.5" text-anchor="middle" font-size="8.5" font-weight="800" fill="#801C24" font-family="sans-serif">2027</text>
                    </g>
                </g>

                <!-- Back Bánh Chưng Xanh Lá Dong (#456B4B) -->
                <g transform="translate(70 18) rotate(8)">
                    <rect x="0" y="0" width="74" height="74" rx="8" fill="#35553A" stroke="#263D2A" stroke-width="1.8"/>
                    <rect x="4" y="4" width="66" height="66" rx="5" fill="#456B4B"/>
                    <line x1="24" y1="2" x2="24" y2="72" stroke="#F5E6BD" stroke-width="2.8"/>
                    <line x1="50" y1="2" x2="50" y2="72" stroke="#F5E6BD" stroke-width="2.8"/>
                    <line x1="2" y1="24" x2="72" y2="24" stroke="#F5E6BD" stroke-width="2.8"/>
                    <line x1="2" y1="50" x2="72" y2="50" stroke="#F5E6BD" stroke-width="2.8"/>
                </g>

                <!-- Front Hero Bánh Chưng Xanh -->
                <g transform="translate(48 42)">
                    <rect x="0" y="0" width="78" height="76" rx="9" fill="#35553A" stroke="#263D2A" stroke-width="2"/>
                    <rect x="4" y="4" width="70" height="68" rx="6" fill="#4E7A55"/>
                    <path d="M4 4L74 72M74 4L4 72" stroke="#35553A" stroke-width="1.2" opacity="0.35"/>
                    <line x1="26" y1="2" x2="26" y2="74" stroke="#F5E6BD" stroke-width="3.4"/>
                    <line x1="52" y1="2" x2="52" y2="74" stroke="#F5E6BD" stroke-width="3.4"/>
                    <line x1="2" y1="26" x2="76" y2="26" stroke="#F5E6BD" stroke-width="3.4"/>
                    <line x1="2" y1="52" x2="76" y2="52" stroke="#F5E6BD" stroke-width="3.4"/>
                    <polygon points="39,19 57,38 39,57 21,38" fill="#B82025" stroke="#D9AE55" stroke-width="1.8"/>
                    <text x="39" y="42" text-anchor="middle" font-size="11.2" font-weight="800" fill="#F5E6BD" font-family="serif">TẾT</text>
                </g>

                <!-- Gleaming Golden Coins (Đồng Xu Vàng Cổ) -->
                <g class="tet-coin-gleam" transform="translate(136 74)">
                    <circle cx="24" cy="24" r="21" fill="#D9AE55" stroke="#801C24" stroke-width="1.6"/>
                    <circle cx="24" cy="24" r="16.5" fill="none" stroke="#F5E6BD" stroke-width="1.2"/>
                    <rect x="17.5" y="17.5" width="13" height="13" rx="1.5" fill="#801C24" stroke="#F5E6BD" stroke-width="1.1"/>
                </g>
                <g class="tet-coin-gleam" transform="translate(166 90)">
                    <circle cx="15" cy="15" r="14" fill="#F5E6BD" stroke="#B88A32" stroke-width="1.5"/>
                    <circle cx="15" cy="15" r="10.5" fill="none" stroke="#D9AE55" stroke-width="1"/>
                    <rect x="10.8" y="10.8" width="8.4" height="8.4" rx="1" fill="#B82025"/>
                </g>

                <!-- Mini Peach Blossom Accent -->
                <g transform="translate(132 114) scale(0.62)">
                    <ellipse cy="-9" rx="5.2" ry="7.8" fill="#F7B2BD"/><ellipse cy="-9" rx="5.2" ry="7.8" fill="#FCE0E5" transform="rotate(72)"/>
                    <ellipse cy="-9" rx="5.2" ry="7.8" fill="#F7B2BD" transform="rotate(144)"/><ellipse cy="-9" rx="5.2" ry="7.8" fill="#FCE0E5" transform="rotate(216)"/>
                    <ellipse cy="-9" rx="5.2" ry="7.8" fill="#F7B2BD" transform="rotate(288)"/><circle r="3.4" fill="#D9AE55"/>
                </g>
            </svg>
        </div>`;
    },

    mountDecorations() {
        const layer = document.getElementById('tetDecorLayer');
        if (!layer || layer.dataset.populated === 'true') return;
        layer.dataset.populated = 'true';
        layer.innerHTML = (
            this.renderPeachBranchLeft()
            + this.renderApricotBranchRight()
            + this.renderBanhChungAndLixi()
        );
    },

    mountAmbientBlossomsAndGoldDust() {
        const layer = document.getElementById('tetBlossomLayer');
        if (!layer || layer.dataset.populated === 'true') return;
        layer.dataset.populated = 'true';

        // 20 refined falling blossoms & petals (Hoa Đào hồng & Hoa Mai vàng, organic speeds)
        const blossomSpecs = [
            { left: '3%', size: '24px', dur: '14s', delay: '-2s', sx: '44px', sm: '-20px', se: '32px', a: '0.9', kind: 'dao_full' },
            { left: '8%', size: '16px', dur: '17s', delay: '-8s', sx: '-34px', sm: '26px', se: '-18px', a: '0.82', kind: 'dao_petal' },
            { left: '13%', size: '22px', dur: '15s', delay: '-5s', sx: '38px', sm: '-22px', se: '26px', a: '0.88', kind: 'mai_full' },
            { left: '18%', size: '17px', dur: '13s', delay: '-11s', sx: '-28px', sm: '20px', se: '-22px', a: '0.82', kind: 'mai_petal' },
            { left: '24%', size: '25px', dur: '18s', delay: '-6s', sx: '-40px', sm: '28px', se: '-22px', a: '0.92', kind: 'dao_full' },
            { left: '29%', size: '16px', dur: '12s', delay: '-3s', sx: '42px', sm: '-16px', se: '28px', a: '0.82', kind: 'dao_petal' },
            { left: '35%', size: '23px', dur: '19s', delay: '-14s', sx: '-28px', sm: '34px', se: '-16px', a: '0.9', kind: 'mai_full' },
            { left: '40%', size: '17px', dur: '14s', delay: '-9s', sx: '36px', sm: '-24px', se: '24px', a: '0.84', kind: 'dao_petal' },
            { left: '46%', size: '24px', dur: '16s', delay: '-4s', sx: '-42px', sm: '26px', se: '-20px', a: '0.92', kind: 'dao_full' },
            { left: '51%', size: '16px', dur: '13s', delay: '-12s', sx: '30px', sm: '-26px', se: '18px', a: '0.8', kind: 'mai_petal' },
            { left: '56%', size: '22px', dur: '17s', delay: '-7s', sx: '-34px', sm: '28px', se: '-18px', a: '0.9', kind: 'mai_full' },
            { left: '61%', size: '17px', dur: '12s', delay: '-1s', sx: '38px', sm: '-20px', se: '26px', a: '0.84', kind: 'dao_petal' },
            { left: '67%', size: '25px', dur: '18s', delay: '-15s', sx: '-32px', sm: '22px', se: '-24px', a: '0.92', kind: 'dao_full' },
            { left: '72%', size: '16px', dur: '14s', delay: '-6s', sx: '32px', sm: '-24px', se: '20px', a: '0.82', kind: 'dao_petal' },
            { left: '77%', size: '23px', dur: '16s', delay: '-10s', sx: '-30px', sm: '26px', se: '-16px', a: '0.88', kind: 'mai_full' },
            { left: '82%', size: '17px', dur: '15s', delay: '-13s', sx: '-26px', sm: '18px', se: '-14px', a: '0.82', kind: 'mai_petal' },
            { left: '86%', size: '24px', dur: '17s', delay: '-3s', sx: '34px', sm: '-22px', se: '24px', a: '0.9', kind: 'dao_full' },
            { left: '90%', size: '16px', dur: '13s', delay: '-8s', sx: '-28px', sm: '24px', se: '-18px', a: '0.82', kind: 'dao_petal' },
            { left: '94%', size: '22px', dur: '18s', delay: '-5s', sx: '-24px', sm: '20px', se: '-16px', a: '0.88', kind: 'mai_full' },
            { left: '97%', size: '17px', dur: '15s', delay: '-11s', sx: '-22px', sm: '16px', se: '-12px', a: '0.82', kind: 'dao_petal' },
        ];

        // 14 luminous slow-rising Golden Light Dust motes (Hạt sáng vàng kim lung linh)
        const goldDustSpecs = [
            { left: '6%', size: '7px', dur: '15s', delay: '-2s', drift: '28px', a: '0.84' },
            { left: '14%', size: '9px', dur: '19s', delay: '-9s', drift: '-24px', a: '0.78' },
            { left: '21%', size: '6px', dur: '16s', delay: '-13s', drift: '22px', a: '0.86' },
            { left: '29%', size: '8px', dur: '20s', delay: '-5s', drift: '-30px', a: '0.8' },
            { left: '36%', size: '10px', dur: '18s', delay: '-11s', drift: '26px', a: '0.84' },
            { left: '44%', size: '7px', dur: '15s', delay: '-3s', drift: '-22px', a: '0.82' },
            { left: '52%', size: '9px', dur: '21s', delay: '-15s', drift: '24px', a: '0.8' },
            { left: '59%', size: '7px', dur: '17s', delay: '-7s', drift: '-26px', a: '0.84' },
            { left: '66%', size: '10px', dur: '19s', delay: '-12s', drift: '20px', a: '0.82' },
            { left: '73%', size: '6px', dur: '16s', delay: '-4s', drift: '-24px', a: '0.85' },
            { left: '80%', size: '9px', dur: '20s', delay: '-10s', drift: '26px', a: '0.8' },
            { left: '86%', size: '7px', dur: '17s', delay: '-6s', drift: '-18px', a: '0.84' },
            { left: '92%', size: '9px', dur: '18s', delay: '-14s', drift: '22px', a: '0.78' },
            { left: '96%', size: '7px', dur: '16s', delay: '-1s', drift: '-20px', a: '0.82' },
        ];

        const blossomsHtml = blossomSpecs.map(s => (
            `<span class="tet-blossom-item" style="left:${s.left};--b-size:${s.size};--fall-dur:${s.dur};--fall-delay:${s.delay};--sway-x:${s.sx};--sway-mid:${s.sm};--sway-end:${s.se};--b-alpha:${s.a};">${this.blossomIcon(s.kind)}</span>`
        )).join('');

        const dustHtml = goldDustSpecs.map(d => (
            `<span class="tet-gold-dust" style="left:${d.left};--d-size:${d.size};--d-dur:${d.dur};--d-delay:${d.delay};--d-drift:${d.drift};--d-alpha:${d.a};"></span>`
        )).join('');

        layer.innerHTML = dustHtml + blossomsHtml;
    },
};

function _ensureTetDecorations() {
    TetDecorations.mountDecorations();
}

function _ensureTetBlossomPetals() {
    TetDecorations.mountAmbientBlossomsAndGoldDust();
}

function applyAppearanceConfig(rawCfg, options = {}) {
    const cfg = { ...DEFAULT_APPEARANCE_CFG, ...(rawCfg || {}) };
    const html = document.documentElement;
    const isTet = cfg.theme_id === 'tet_2027';

    html.setAttribute('data-ui-theme', isTet ? 'tet_2027' : 'default');
    html.setAttribute('data-tet-banner', isTet && cfg.show_banner && !AppearanceState.bannerDismissed ? 'true' : 'false');
    html.setAttribute('data-tet-petals', isTet && cfg.show_petals ? 'true' : 'false');
    html.setAttribute('data-tet-decor', isTet && cfg.show_decorations !== false ? 'true' : 'false');
    html.setAttribute('data-tet-wallboard', isTet && cfg.apply_wallboard ? 'true' : 'false');

    if (isTet && cfg.show_decorations !== false) {
        _ensureTetDecorations();
    }
    if (isTet && cfg.show_petals) {
        _ensureTetBlossomPetals();
    }

    const greetingVal = cfg.greeting_text || DEFAULT_APPEARANCE_CFG.greeting_text;
    const greetEl = document.getElementById('tetGreetingText');
    if (greetEl) greetEl.textContent = greetingVal;
    const wbGreetEl = document.getElementById('wallboardTetGreetingText');
    if (wbGreetEl) wbGreetEl.textContent = greetingVal;

    const countdownVal = _computeTet2027CountdownLabel();
    const countdownEl = document.getElementById('tetCountdownBadge');
    if (countdownEl) countdownEl.textContent = countdownVal;
    const wbCountdownEl = document.getElementById('wallboardTetCountdownBadge');
    if (wbCountdownEl) wbCountdownEl.textContent = countdownVal;

    if (options.applyColorModeIfUnset) {
        const userHasChosen = Boolean(localStorage.getItem('nvr_ui_theme_v2'));
        if (!userHasChosen && (cfg.default_color_mode === 'light' || cfg.default_color_mode === 'dark')) {
            applyTheme(cfg.default_color_mode, false);
        }
    }

    if (options.rerenderDashboard && AppState.currentTab === 'dashboard' && AppState.dashboardStats) {
        const items = AppState.dashboardStats.nvr_storage_breakdown || AppState.nvrs;
        if (typeof renderWallboardTelemetryHud === 'function') {
            renderWallboardTelemetryHud(AppState.dashboardStats, items);
        }
        if (typeof renderDashboardNvrStorage === 'function') {
            renderDashboardNvrStorage(items);
        }
    }
}

async function loadGlobalAppearance(applyColorModeIfUnset = false) {
    try {
        const cached = localStorage.getItem('nvr_ui_appearance_v1');
        if (cached) {
            const parsed = JSON.parse(cached);
            AppearanceState.saved = { ...DEFAULT_APPEARANCE_CFG, ...parsed };
            AppearanceState.draft = { ...AppearanceState.saved };
            applyAppearanceConfig(AppearanceState.saved, { applyColorModeIfUnset });
        }
    } catch {
        // Ignore corrupted cache
    }

    try {
        const resp = await fetch(`${API_BASE}/settings/appearance`, {
            headers: { 'Accept': 'application/json' },
        });
        if (resp.ok) {
            const serverCfg = await resp.json();
            AppearanceState.saved = { ...DEFAULT_APPEARANCE_CFG, ...(serverCfg || {}) };
            AppearanceState.draft = { ...AppearanceState.saved };
            AppearanceState.lastSyncMs = Date.now();
            localStorage.setItem('nvr_ui_appearance_v1', JSON.stringify(AppearanceState.saved));
            applyAppearanceConfig(AppearanceState.saved, { applyColorModeIfUnset });
        }
    } catch (err) {
        console.warn('Could not load global appearance settings:', err);
    }
}

async function syncGlobalAppearanceSilently() {
    if (Date.now() - AppearanceState.lastSyncMs < 60 * 1000) return;
    AppearanceState.lastSyncMs = Date.now();
    try {
        const resp = await fetch(`${API_BASE}/settings/appearance`, {
            headers: { 'Accept': 'application/json' },
        });
        if (!resp.ok) return;
        const serverCfg = { ...DEFAULT_APPEARANCE_CFG, ...(await resp.json()) };
        const prevSig = JSON.stringify(AppearanceState.saved);
        const nextSig = JSON.stringify(serverCfg);
        if (prevSig !== nextSig) {
            AppearanceState.saved = serverCfg;
            AppearanceState.draft = { ...serverCfg };
            AppearanceState.bannerDismissed = false;
            localStorage.setItem('nvr_ui_appearance_v1', nextSig);
            applyAppearanceConfig(serverCfg, { rerenderDashboard: true });
        }
    } catch {
        // Ignore transient network errors
    }
}

function dismissTetBannerForSession() {
    AppearanceState.bannerDismissed = true;
    document.documentElement.setAttribute('data-tet-banner', 'false');
}

function _syncAppearancePageUI(cfg, isDirty = false) {
    const activeTheme = cfg.theme_id || 'default';
    ['default', 'tet_2027'].forEach(tid => {
        const card = document.getElementById(`themeCard_${tid}`);
        const tag = document.getElementById(`themeActiveTag_${tid}`);
        if (card) card.classList.toggle('active', tid === activeTheme);
        if (tag) tag.classList.toggle('hidden', tid !== activeTheme);
    });

    const badge = document.getElementById('appearanceActiveBadge');
    if (badge) {
        badge.textContent = activeTheme === 'tet_2027'
            ? 'Đang chọn: Tết Đinh Mùi 2027'
            : 'Đang chọn: Mặc định Doanh nghiệp';
        badge.className = activeTheme === 'tet_2027'
            ? 'badge badge-warning font-semibold'
            : 'badge badge-info font-semibold';
    }

    const elBanner = document.getElementById('appShowBanner');
    const elDecor = document.getElementById('appShowDecorations');
    const elPetals = document.getElementById('appShowPetals');
    const elWb = document.getElementById('appApplyWallboard');
    const elGreeting = document.getElementById('appGreetingText');
    const elColorMode = document.getElementById('appDefaultColorMode');
    if (elBanner) elBanner.checked = Boolean(cfg.show_banner);
    if (elDecor) elDecor.checked = cfg.show_decorations !== false;
    if (elPetals) elPetals.checked = Boolean(cfg.show_petals);
    if (elWb) elWb.checked = Boolean(cfg.apply_wallboard);
    if (elGreeting) elGreeting.value = cfg.greeting_text || DEFAULT_APPEARANCE_CFG.greeting_text;
    if (elColorMode) elColorMode.value = cfg.default_color_mode || 'user';

    const notice = document.getElementById('appearancePreviewNotice');
    if (notice) notice.classList.toggle('hidden', !isDirty);
}

async function loadAppearanceSettingsView(forceServerReload = false) {
    if (forceServerReload || AppearanceState.lastSyncMs === 0) {
        await loadGlobalAppearance(false);
    }
    AppearanceState.draft = { ...AppearanceState.saved };
    AppearanceState.isPreviewDirty = false;
    AppearanceState.bannerDismissed = false;
    applyAppearanceConfig(AppearanceState.saved, { rerenderDashboard: false });
    _syncAppearancePageUI(AppearanceState.draft, false);
}

function selectAppearancePreset(themeId) {
    AppearanceState.draft.theme_id = themeId === 'tet_2027' ? 'tet_2027' : 'default';
    AppearanceState.bannerDismissed = false;
    AppearanceState.isPreviewDirty = JSON.stringify(AppearanceState.draft) !== JSON.stringify(AppearanceState.saved);
    applyAppearanceConfig(AppearanceState.draft, { rerenderDashboard: false });
    _syncAppearancePageUI(AppearanceState.draft, AppearanceState.isPreviewDirty);
}

function onAppearanceFormPreview() {
    const elBanner = document.getElementById('appShowBanner');
    const elDecor = document.getElementById('appShowDecorations');
    const elPetals = document.getElementById('appShowPetals');
    const elWb = document.getElementById('appApplyWallboard');
    const elGreeting = document.getElementById('appGreetingText');
    const elColorMode = document.getElementById('appDefaultColorMode');

    AppearanceState.draft = {
        ...AppearanceState.draft,
        show_banner: elBanner ? elBanner.checked : true,
        show_decorations: elDecor ? elDecor.checked : true,
        show_petals: elPetals ? elPetals.checked : true,
        apply_wallboard: elWb ? elWb.checked : true,
        greeting_text: elGreeting ? (elGreeting.value.trim() || DEFAULT_APPEARANCE_CFG.greeting_text) : DEFAULT_APPEARANCE_CFG.greeting_text,
        default_color_mode: elColorMode ? elColorMode.value : 'user',
    };
    AppearanceState.bannerDismissed = false;
    AppearanceState.isPreviewDirty = JSON.stringify(AppearanceState.draft) !== JSON.stringify(AppearanceState.saved);
    applyAppearanceConfig(AppearanceState.draft, { rerenderDashboard: false });

    const notice = document.getElementById('appearancePreviewNotice');
    if (notice) notice.classList.toggle('hidden', !AppearanceState.isPreviewDirty);
}

function setAppearanceGreetingPreset(text) {
    const elGreeting = document.getElementById('appGreetingText');
    if (elGreeting) elGreeting.value = text;
    onAppearanceFormPreview();
}

async function saveAppearanceSettings() {
    const btn = document.getElementById('btnSaveAppearance');
    if (btn) {
        btn.disabled = true;
        btn.innerHTML = '<i class="ph ph-spinner-gap animate-spin text-base"></i><span>Đang lưu...</span>';
    }
    try {
        onAppearanceFormPreview();
        const res = await apiRequest('/settings/appearance', {
            method: 'POST',
            body: JSON.stringify(AppearanceState.draft),
        });
        const savedCfg = (res && res.config) ? { ...DEFAULT_APPEARANCE_CFG, ...res.config } : { ...AppearanceState.draft };
        AppearanceState.saved = savedCfg;
        AppearanceState.draft = { ...savedCfg };
        AppearanceState.isPreviewDirty = false;
        AppearanceState.lastSyncMs = Date.now();
        localStorage.setItem('nvr_ui_appearance_v1', JSON.stringify(savedCfg));

        if (savedCfg.default_color_mode === 'light' || savedCfg.default_color_mode === 'dark') {
            applyTheme(savedCfg.default_color_mode, false);
        }
        applyAppearanceConfig(savedCfg, { rerenderDashboard: true });
        _syncAppearancePageUI(savedCfg, false);

        if (typeof showToast === 'function') {
            showToast((res && res.message) || 'Đã lưu chủ đề giao diện cho toàn hệ thống!', 'success');
        }
    } catch (err) {
        if (typeof showToast === 'function') {
            showToast(`Lưu chủ đề thất bại: ${err.message}`, 'error');
        }
    } finally {
        if (btn) {
            btn.disabled = false;
            btn.innerHTML = '<i class="ph ph-floppy-disk text-base"></i><span>Lưu &amp; Áp Dụng Toàn Hệ Thống</span>';
        }
    }
}

async function resetAppearanceToDefault() {
    AppearanceState.draft = { ...DEFAULT_APPEARANCE_CFG };
    AppearanceState.bannerDismissed = false;
    _syncAppearancePageUI(AppearanceState.draft, true);
    applyAppearanceConfig(AppearanceState.draft, { rerenderDashboard: false });
    await saveAppearanceSettings();
}
