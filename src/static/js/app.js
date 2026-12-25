/**
 * Enterprise NVR Management System - Master Orchestrator
 */

document.addEventListener('DOMContentLoaded', async () => {
    // 0. Mount all modular HTML views and components via ViewRouter
    await ViewRouter.init();

    // 0.1 Initialize Theme & Sidebar preference
    initTheme();
    initSidebarState();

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
    } else if (AppState.currentTab === 'users') {
        loadUsersData(showLoading);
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
        if (typeof renderDashboardNvrStorage === 'function') {
            renderDashboardNvrStorage(AppState.dashboardStats.nvr_storage_breakdown || AppState.nvrs);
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
