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

// =============================================================================
// Modular Tết 2027 (Xuân Đinh Mùi) Component Architecture
// Strictly decoupled from monitoring/polling logic; controlled by TET_THEME_ENABLED
// Components:
//   1. TetBackground            2. PeachBlossomDecoration   3. ApricotBlossomDecoration
//   4. LanternDecoration        5. TetCloudDecoration       6. TetMascot
//   7. TetGreetingBanner        8. FallingPetals (Canvas)   9. FireworksAnimation (Canvas)
//   10. TetThemeProvider
// =============================================================================

const TetBackground = {
    renderBronzeDrumSvg() {
        return `
        <svg class="tet-trong-dong-svg" viewBox="0 0 600 600" fill="none" xmlns="http://www.w3.org/2000/svg" aria-hidden="true">
            <g stroke="#F5D378" opacity="0.65">
                <circle cx="300" cy="300" r="286" stroke-width="1.4" stroke-dasharray="6 6"/>
                <circle cx="300" cy="300" r="264" stroke-width="2"/>
                <circle cx="300" cy="300" r="236" stroke-width="1.1"/>
                <circle cx="300" cy="300" r="204" stroke-width="1.6" stroke-dasharray="10 8"/>
                <circle cx="300" cy="300" r="168" stroke-width="1.2"/>
                <circle cx="300" cy="300" r="128" stroke-width="1.8"/>
                <circle cx="300" cy="300" r="92" stroke-width="1.2" stroke-dasharray="4 5"/>
                <circle cx="300" cy="300" r="52" stroke-width="2" fill="rgba(217,174,85,0.08)"/>
            </g>
            <!-- 14-Ray Đông Sơn Sunburst -->
            <g fill="#F5D378" opacity="0.48" transform="translate(300 300)">
                ${Array.from({ length: 14 }, (_, i) => {
                    const deg = (i * 360) / 14;
                    return `<polygon points="0,-122 8,-54 -8,-54" transform="rotate(${deg.toFixed(1)})"/>`;
                }).join('')}
                <circle r="32" fill="rgba(245,211,120,0.22)" stroke="#F5D378" stroke-width="1.5"/>
            </g>
        </svg>`;
    },

    mount() {
        const layer = document.getElementById('tetBgLayer');
        if (!layer || layer.dataset.populated === 'true') return;
        layer.dataset.populated = 'true';
        layer.innerHTML = this.renderBronzeDrumSvg();
    },
};

const PeachBlossomDecoration = {
    _blossom(x, y, s, c1, c2) {
        return `<g transform="translate(${x} ${y}) scale(${s})">
            <ellipse cy="-9.5" rx="5.6" ry="8.2" fill="${c1}" stroke="#FFDAE3" stroke-width="0.6"/>
            <ellipse cy="-9.5" rx="5.6" ry="8.2" fill="${c2}" stroke="#FFDAE3" stroke-width="0.6" transform="rotate(72)"/>
            <ellipse cy="-9.5" rx="5.6" ry="8.2" fill="${c1}" stroke="#FFDAE3" stroke-width="0.6" transform="rotate(144)"/>
            <ellipse cy="-9.5" rx="5.6" ry="8.2" fill="${c2}" stroke="#FFDAE3" stroke-width="0.6" transform="rotate(216)"/>
            <ellipse cy="-9.5" rx="5.6" ry="8.2" fill="${c1}" stroke="#FFDAE3" stroke-width="0.6" transform="rotate(288)"/>
            <circle r="3.6" fill="#FFD166"/>
            <circle r="1.5" fill="#FFF9EF"/>
        </g>`;
    },

    render() {
        return `
        <div class="tet-corner-branch-left">
            <svg viewBox="0 0 320 220" fill="none" xmlns="http://www.w3.org/2000/svg" class="w-full h-full">
                <!-- Deep Lacquer Wood Boughs -->
                <path d="M-12 18C44 30 98 48 164 58C214 66 254 54 294 34" stroke="#4D1A18" stroke-width="7.5" stroke-linecap="round"/>
                <path d="M-12 18C44 30 98 48 164 58C214 66 254 54 294 34" stroke="#7A3228" stroke-width="3.5" stroke-linecap="round"/>
                <path d="M56 34C92 72 118 112 148 148" stroke="#5B221D" stroke-width="5.2" stroke-linecap="round"/>
                <path d="M138 55C172 84 198 106 238 114" stroke="#5B221D" stroke-width="4" stroke-linecap="round"/>
                <path d="M24 26C30 74 28 120 12 168" stroke="#4D1A18" stroke-width="4.8" stroke-linecap="round"/>
                <!-- Fresh Spring Jade Leaves -->
                <path d="M108 42C116 28 134 25 138 40C126 46 116 47 108 42Z" fill="#456B4B"/>
                <path d="M206 56C218 44 234 46 234 61C222 65 212 62 206 56Z" fill="#5E8F66"/>
                <path d="M90 96C74 101 66 114 78 122C90 116 95 106 90 96Z" fill="#456B4B"/>
                <path d="M174 96C188 88 202 93 198 106C185 109 178 104 174 96Z" fill="#5E8F66"/>
                <path d="M36 110C48 106 56 116 48 126C38 124 34 118 36 110Z" fill="#456B4B"/>
                <!-- Lush Blooming Pink Peach Blossoms (Hoa Đào Xuân) -->
                ${this._blossom(36, 36, 1.15, '#FF8FA8', '#FFC2D1')}
                ${this._blossom(96, 44, 1.28, '#FF6B91', '#FFB3C6')}
                ${this._blossom(162, 58, 1.32, '#FF7D9E', '#FFC8D6')}
                ${this._blossom(234, 52, 1.08, '#FFA3B8', '#FFD6E0')}
                ${this._blossom(284, 38, 0.9, '#FF7D9E', '#FFC2D1')}
                ${this._blossom(118, 108, 1.15, '#FF6B91', '#FFB3C6')}
                ${this._blossom(146, 144, 0.92, '#FF8FA8', '#FFD6E0')}
                ${this._blossom(208, 104, 1.02, '#FF7D9E', '#FFC2D1')}
                ${this._blossom(46, 98, 1.06, '#FF6B91', '#FFC2D1')}
                ${this._blossom(18, 148, 0.94, '#FF8FA8', '#FFD6E0')}
                <!-- Tender Buds -->
                <circle cx="298" cy="32" r="5" fill="#FF6B91"/>
                <circle cx="242" cy="116" r="4.6" fill="#FF8FA8"/>
                <circle cx="154" cy="156" r="4.5" fill="#FF6B91"/>
            </svg>
        </div>
        <!-- Wide-TV Wallboard Left Vertical Festive Couplet (Tết Đoàn Viên) -->
        <div class="tet-side-couplet tet-side-couplet-left" aria-hidden="true">
            <div class="tet-couplet-rod"></div>
            <div class="tet-couplet-body">
                <span>Tết</span>
                <span>Đoàn</span>
                <span>Viên</span>
            </div>
            <div class="tet-couplet-rod"></div>
            <div class="tet-couplet-tassel"></div>
        </div>`;
    },
};

const ApricotBlossomDecoration = {
    _mai(x, y, s, c1, c2) {
        return `<g transform="translate(${x} ${y}) scale(${s})">
            <ellipse cy="-9" rx="5.4" ry="8" fill="${c1}" stroke="#FFF2B2" stroke-width="0.6"/>
            <ellipse cy="-9" rx="5.4" ry="8" fill="${c2}" stroke="#FFF2B2" stroke-width="0.6" transform="rotate(72)"/>
            <ellipse cy="-9" rx="5.4" ry="8" fill="${c1}" stroke="#FFF2B2" stroke-width="0.6" transform="rotate(144)"/>
            <ellipse cy="-9" rx="5.4" ry="8" fill="${c2}" stroke="#FFF2B2" stroke-width="0.6" transform="rotate(216)"/>
            <ellipse cy="-9" rx="5.4" ry="8" fill="${c1}" stroke="#FFF2B2" stroke-width="0.6" transform="rotate(288)"/>
            <circle r="3.4" fill="#B82025"/>
            <circle r="1.4" fill="#FFE885"/>
        </g>`;
    },

    render() {
        return `
        <div class="tet-corner-branch-right">
            <svg viewBox="0 0 320 220" fill="none" xmlns="http://www.w3.org/2000/svg" class="w-full h-full">
                <!-- Curved Golden Apricot Wood Bough -->
                <path d="M332 18C276 32 222 48 156 58C108 66 68 54 32 34" stroke="#4D1A18" stroke-width="7.5" stroke-linecap="round"/>
                <path d="M332 18C276 32 222 48 156 58C108 66 68 54 32 34" stroke="#7A3228" stroke-width="3.4" stroke-linecap="round"/>
                <path d="M262 36C230 74 206 112 182 146" stroke="#5B221D" stroke-width="5" stroke-linecap="round"/>
                <path d="M294 26C288 78 292 126 306 174" stroke="#4D1A18" stroke-width="4.6" stroke-linecap="round"/>
                <!-- Jade Leaves -->
                <path d="M210 42C200 28 184 26 180 40C192 46 202 47 210 42Z" fill="#456B4B"/>
                <path d="M114 54C102 42 86 45 86 60C98 64 108 60 114 54Z" fill="#5E8F66"/>
                <path d="M236 96C250 100 258 112 248 122C236 116 232 106 236 96Z" fill="#456B4B"/>
                <!-- Golden Apricot Blossoms (Hoa Mai Vàng Rực Rỡ) -->
                ${this._mai(282, 36, 1.18, '#FFD147', '#FFF0A6')}
                ${this._mai(224, 44, 1.3, '#FFC125', '#FFE885')}
                ${this._mai(156, 56, 1.24, '#FFD147', '#FFF0A6')}
                ${this._mai(90, 50, 1.04, '#FFC125', '#FFE885')}
                ${this._mai(42, 38, 0.88, '#FFD147', '#FFF0A6')}
                ${this._mai(208, 102, 1.12, '#FFC125', '#FFE885')}
                ${this._mai(262, 92, 1.08, '#FFD147', '#FFF0A6')}
                ${this._mai(294, 146, 0.96, '#FFC125', '#FFE885')}
                <!-- Hanging Crimson Diamond "Tết" Charm -->
                <g transform="translate(268 106)">
                    <g class="tet-lantern-swing delayed">
                        <line x1="0" y1="0" x2="0" y2="14" stroke="#FFD147" stroke-width="1.8"/>
                        <polygon points="0,14 22,36 0,58 -22,36" fill="#C41922" stroke="#FFD147" stroke-width="2.2"/>
                        <polygon points="0,20 16,36 0,52 -16,36" fill="none" stroke="#FFE885" stroke-width="1"/>
                        <text x="0" y="40.5" text-anchor="middle" font-size="13.5" font-weight="800" fill="#FFE885" font-family="serif">Tết</text>
                        <line x1="0" y1="58" x2="0" y2="76" stroke="#FFD147" stroke-width="2.2" stroke-linecap="round"/>
                    </g>
                </g>
                <circle cx="30" cy="34" r="4.8" fill="#FFD147"/>
                <circle cx="178" cy="150" r="4.6" fill="#FFC125"/>
            </svg>
        </div>
        <!-- Wide-TV Wallboard Right Vertical Festive Couplet (Vạn Sự Như Ý) -->
        <div class="tet-side-couplet tet-side-couplet-right" aria-hidden="true">
            <div class="tet-couplet-rod"></div>
            <div class="tet-couplet-body">
                <span>Vạn</span>
                <span>Sự</span>
                <span>Như</span>
                <span>Ý</span>
            </div>
            <div class="tet-couplet-rod"></div>
            <div class="tet-couplet-tassel"></div>
        </div>`;
    },
};

const LanternDecoration = {
    _lanternSvg(idSuffix, label, scale = 1, delayed = false) {
        return `
        <svg viewBox="0 0 88 148" fill="none" xmlns="http://www.w3.org/2000/svg" class="w-full h-full">
            <defs>
                <radialGradient id="tetLanternGlow_${idSuffix}" cx="50%" cy="46%" r="52%">
                    <stop offset="0%" stop-color="#FFE07D"/>
                    <stop offset="38%" stop-color="#E52B25"/>
                    <stop offset="85%" stop-color="#9A0E18"/>
                    <stop offset="100%" stop-color="#6B070E"/>
                </radialGradient>
            </defs>
            <g transform="translate(44 4) scale(${scale})">
                <g class="tet-lantern-swing ${delayed ? 'delayed' : ''}">
                    <line x1="0" y1="0" x2="0" y2="20" stroke="#F5C953" stroke-width="2.4"/>
                    <rect x="-15" y="20" width="30" height="7" rx="2.5" fill="#F5C953" stroke="#801C24" stroke-width="1"/>
                    <!-- Soft Warm Lantern Halo -->
                    <ellipse cx="0" cy="56" rx="34" ry="34" fill="rgba(255, 196, 61, 0.2)"/>
                    <ellipse cx="0" cy="56" rx="28" ry="30" fill="url(#tetLanternGlow_${idSuffix})" stroke="#F5C953" stroke-width="2"/>
                    <ellipse cx="0" cy="56" rx="16" ry="29" fill="none" stroke="#F5C953" stroke-width="1.2" opacity="0.82"/>
                    <ellipse cx="0" cy="56" rx="6" ry="29" fill="none" stroke="#FFF2B2" stroke-width="0.9" opacity="0.65"/>
                    ${label ? `
                    <circle cx="0" cy="56" r="11.5" fill="#FFF2B2" stroke="#801C24" stroke-width="1.2"/>
                    <text x="0" y="60.5" text-anchor="middle" font-size="11.5" font-weight="800" fill="#801C24" font-family="serif">${label}</text>
                    ` : ''}
                    <rect x="-13" y="84" width="26" height="6.5" rx="2" fill="#F5C953" stroke="#801C24" stroke-width="1"/>
                    <circle cx="0" cy="94" r="3.5" fill="#F5C953"/>
                    <line x1="0" y1="97" x2="0" y2="128" stroke="#D61F26" stroke-width="4" stroke-linecap="round"/>
                    <line x1="-5" y1="98" x2="-8" y2="122" stroke="#F5C953" stroke-width="1.8" stroke-linecap="round"/>
                    <line x1="5" y1="98" x2="8" y2="122" stroke="#F5C953" stroke-width="1.8" stroke-linecap="round"/>
                </g>
            </g>
        </svg>`;
    },

    render() {
        return `
        <div class="tet-lantern-cluster tet-lantern-left-1">${this._lanternSvg('l1', 'Phúc', 0.96, false)}</div>
        <div class="tet-lantern-cluster tet-lantern-left-2">${this._lanternSvg('l2', '', 0.72, true)}</div>
        <div class="tet-lantern-cluster tet-lantern-right-1">${this._lanternSvg('r1', 'Lộc', 0.88, true)}</div>`;
    },
};

const TetCloudDecoration = {
    render() {
        return `
        <!-- Bottom-Left: Bánh Chưng Xanh, Bao Lì Xì, Thỏi Vàng & Golden Clouds -->
        <div class="tet-corner-bottom-left">
            <svg viewBox="0 0 260 155" fill="none" xmlns="http://www.w3.org/2000/svg" class="w-full h-full">
                <!-- Traditional Golden Clouds & Waves Base -->
                <path d="M-10 148C14 122 52 118 76 134C96 116 134 118 152 138C172 126 204 132 220 152H-10Z" fill="#D99B2B" opacity="0.9"/>
                <path d="M-10 154C16 132 54 128 80 142C102 128 136 130 156 146C180 136 212 142 232 158H-10Z" fill="#F5C953" stroke="#FFF2B2" stroke-width="1.4"/>
                <!-- Bánh Chưng Xanh Lá Dong -->
                <g transform="translate(82 34) rotate(7)">
                    <rect x="0" y="0" width="64" height="64" rx="8" fill="#2E4E34" stroke="#1E3622" stroke-width="1.8"/>
                    <rect x="4" y="4" width="56" height="56" rx="5" fill="#456B4B"/>
                    <line x1="21" y1="2" x2="21" y2="62" stroke="#F5E6BD" stroke-width="2.8"/>
                    <line x1="43" y1="2" x2="43" y2="62" stroke="#F5E6BD" stroke-width="2.8"/>
                    <line x1="2" y1="21" x2="62" y2="21" stroke="#F5E6BD" stroke-width="2.8"/>
                    <line x1="2" y1="43" x2="62" y2="43" stroke="#F5E6BD" stroke-width="2.8"/>
                </g>
                <!-- Floating Lucky Red Envelopes (Bao Lì Xì) -->
                <g transform="translate(14 48) rotate(-14)">
                    <g class="tet-lixi-float">
                        <rect x="0" y="0" width="46" height="68" rx="5.5" fill="#C41922" stroke="#FFD147" stroke-width="2"/>
                        <path d="M0 16Q23 30 46 16" fill="#8E0E18" stroke="#FFD147" stroke-width="1.4"/>
                        <circle cx="23" cy="39" r="11" fill="#FFF2B2" stroke="#D9AE55" stroke-width="1.3"/>
                        <text x="23" y="42.5" text-anchor="middle" font-size="8.4" font-weight="800" fill="#8E0E18" font-family="sans-serif">2027</text>
                    </g>
                </g>
                <g transform="translate(52 72) rotate(10)">
                    <rect x="0" y="0" width="42" height="60" rx="5" fill="#B82025" stroke="#FFD147" stroke-width="1.8"/>
                    <path d="M0 14Q21 26 42 14" fill="#801C24" stroke="#FFD147" stroke-width="1.3"/>
                    <circle cx="21" cy="34" r="9" fill="#FFD147"/>
                    <text x="21" y="37.5" text-anchor="middle" font-size="9" font-weight="800" fill="#801C24" font-family="serif">Tết</text>
                </g>
                <!-- Gleaming Gold Ingot (Thỏi Vàng) & Ancient Coin -->
                <g class="tet-coin-gleam" transform="translate(108 92)">
                    <path d="M8 22C10 8 44 8 46 22C54 22 58 26 52 36C44 44 10 44 2 36C-4 26 0 22 8 22Z" fill="#FFD147" stroke="#B87D14" stroke-width="1.6"/>
                    <ellipse cx="27" cy="20" rx="14" ry="8" fill="#FFF2B2" stroke="#D99B2B" stroke-width="1.2"/>
                </g>
                <g class="tet-coin-gleam" transform="translate(168 104)">
                    <circle cx="17" cy="17" r="15" fill="#FFD147" stroke="#801C24" stroke-width="1.5"/>
                    <circle cx="17" cy="17" r="11" fill="none" stroke="#FFF2B2" stroke-width="1.1"/>
                    <rect x="12" y="12" width="10" height="10" rx="1" fill="#801C24"/>
                </g>
            </svg>
        </div>
        <!-- Bottom-Right: Traditional Golden Clouds, Waves, Gold Ingots & Lì Xì -->
        <div class="tet-corner-banhchung">
            <svg viewBox="0 0 240 144" fill="none" xmlns="http://www.w3.org/2000/svg" class="w-full h-full">
                <!-- Stylized Golden Clouds & Wave Corner -->
                <path d="M30 142C48 118 82 116 106 132C126 112 164 114 184 130C202 116 228 118 248 134V148H30Z" fill="#D99B2B" opacity="0.9"/>
                <path d="M18 148C44 128 84 126 108 140C132 122 172 124 194 138C212 126 232 128 248 140V152H18Z" fill="#F5C953" stroke="#FFF2B2" stroke-width="1.4"/>
                <!-- Gold Sycee Ingots -->
                <g class="tet-coin-gleam" transform="translate(96 82)">
                    <path d="M8 22C10 8 44 8 46 22C54 22 58 26 52 36C44 44 10 44 2 36C-4 26 0 22 8 22Z" fill="#FFD147" stroke="#B87D14" stroke-width="1.6"/>
                    <ellipse cx="27" cy="20" rx="14" ry="8" fill="#FFF2B2" stroke="#D99B2B" stroke-width="1.2"/>
                </g>
                <!-- Floating Lucky Red Envelope -->
                <g transform="translate(166 54) rotate(12)">
                    <g class="tet-lixi-float">
                        <rect x="0" y="0" width="44" height="64" rx="5" fill="#C41922" stroke="#FFD147" stroke-width="1.8"/>
                        <path d="M0 15Q22 27 44 15" fill="#8E0E18" stroke="#FFD147" stroke-width="1.3"/>
                        <circle cx="22" cy="36" r="10" fill="#FFF2B2" stroke="#D9AE55" stroke-width="1.2"/>
                        <text x="22" y="39.5" text-anchor="middle" font-size="8.2" font-weight="800" fill="#8E0E18" font-family="sans-serif">2027</text>
                    </g>
                </g>
                <!-- Golden Coin -->
                <g class="tet-coin-gleam" transform="translate(54 96)">
                    <circle cx="16" cy="16" r="14.5" fill="#FFD147" stroke="#801C24" stroke-width="1.5"/>
                    <circle cx="16" cy="16" r="10.5" fill="none" stroke="#FFF2B2" stroke-width="1.1"/>
                    <rect x="11.5" y="11.5" width="9" height="9" rx="1" fill="#801C24"/>
                </g>
            </svg>
        </div>
        <!-- Bottom Golden Stylized Wave Strip (Wallboard Floor Accent) -->
        <div class="tet-bottom-wave-bar" aria-hidden="true">
            <svg viewBox="0 0 1440 36" preserveAspectRatio="none" fill="none" class="w-full h-full">
                <path d="M0 24Q60 8 120 24T240 24T360 24T480 24T600 24T720 24T840 24T960 24T1080 24T1200 24T1320 24T1440 24V36H0Z" fill="rgba(217, 174, 85, 0.22)"/>
                <path d="M0 24Q60 8 120 24T240 24T360 24T480 24T600 24T720 24T840 24T960 24T1080 24T1200 24T1320 24T1440 24" stroke="rgba(255, 224, 130, 0.55)" stroke-width="1.4"/>
            </svg>
        </div>`;
    },
};

const TetMascot = {
    assetUrl: '/static/img/tet-mascot-goat-2027.png',
    sync() {
        document.querySelectorAll('.tet-mascot-img').forEach((img) => {
            if (!img.getAttribute('src')) {
                img.setAttribute('src', this.assetUrl);
            }
        });
    },
};

const TetGreetingBanner = {
    sync(cfg) {
        const greetingVal = (cfg && cfg.greeting_text) || DEFAULT_APPEARANCE_CFG.greeting_text;
        const greetEl = document.getElementById('tetGreetingText');
        if (greetEl) greetEl.textContent = greetingVal;
        const wbGreetEl = document.getElementById('wallboardTetGreetingText');
        if (wbGreetEl) {
            wbGreetEl.textContent = greetingVal || 'An Khang Thịnh Vượng – Vạn Sự Như Ý!';
        }
        const countdownVal = _computeTet2027CountdownLabel();
        const countdownEl = document.getElementById('tetCountdownBadge');
        if (countdownEl) countdownEl.textContent = countdownVal;
        const wbCountdownEl = document.getElementById('wallboardTetCountdownBadge');
        if (wbCountdownEl) wbCountdownEl.textContent = countdownVal;
        TetMascot.sync();
    },
};

/**
 * High-Performance Canvas 2D Falling Petals Engine (20–35 simultaneous petals)
 * Pink Peach Petals (Hoa Đào), Yellow Apricot Blossoms (Hoa Mai) & Golden Sparkles.
 * Auto-pauses when document is hidden or Tết petals are disabled.
 */
const FallingPetals = {
    _canvas: null,
    _ctx: null,
    _rafId: null,
    _running: false,
    _petals: [],
    _lastTime: 0,
    _boundResize: null,
    _boundVis: null,

    _targetCount() {
        const w = window.innerWidth || 1280;
        if (w < 768) return 14;
        if (w >= 1600) return 30;
        return 24;
    },

    _spawnPetal(randomY = false) {
        const w = window.innerWidth || 1280;
        const h = window.innerHeight || 720;
        const roll = Math.random();
        // 46% peach petal, 26% apricot blossom, 14% full peach blossom, 14% golden sparkle
        const kind = roll < 0.46 ? 'peach_petal' : (roll < 0.72 ? 'apricot_flower' : (roll < 0.86 ? 'peach_flower' : 'gold_spark'));
        const size = kind === 'gold_spark'
            ? (2.2 + Math.random() * 2.8)
            : (kind.endsWith('flower') ? (7.5 + Math.random() * 6.5) : (5.5 + Math.random() * 5.8));
        return {
            kind,
            x: Math.random() * (w + 120) - 60,
            y: randomY ? (Math.random() * h) : (-20 - Math.random() * 90),
            size,
            vy: kind === 'gold_spark' ? (16 + Math.random() * 20) : (26 + Math.random() * 34),
            vxBase: (Math.random() - 0.35) * 18,
            swayAmp: 18 + Math.random() * 30,
            swayFreq: 0.45 + Math.random() * 0.75,
            rot: Math.random() * Math.PI * 2,
            rotSpd: (Math.random() - 0.5) * 1.4,
            flipPhase: Math.random() * Math.PI * 2,
            flipSpd: 0.9 + Math.random() * 1.4,
            alpha: kind === 'gold_spark' ? (0.45 + Math.random() * 0.42) : (0.58 + Math.random() * 0.34),
            phase: Math.random() * Math.PI * 2,
        };
    },

    _resize() {
        if (!this._canvas) return;
        const dpr = Math.min(window.devicePixelRatio || 1, 2);
        const w = window.innerWidth || 1280;
        const h = window.innerHeight || 720;
        this._canvas.width = Math.floor(w * dpr);
        this._canvas.height = Math.floor(h * dpr);
        if (this._ctx) this._ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
        const target = this._targetCount();
        while (this._petals.length < target) this._petals.push(this._spawnPetal(true));
        if (this._petals.length > target) this._petals.length = target;
    },

    _drawPetal(ctx, p) {
        ctx.save();
        ctx.translate(p.x, p.y);
        ctx.globalAlpha = p.alpha;

        if (p.kind === 'gold_spark') {
            const pulse = 0.65 + 0.35 * Math.sin(p.flipPhase * 2);
            ctx.globalAlpha = p.alpha * pulse;
            const g = ctx.createRadialGradient(0, 0, 0, 0, 0, p.size * 2.2);
            g.addColorStop(0, 'rgba(255, 248, 200, 1)');
            g.addColorStop(0.45, 'rgba(245, 201, 83, 0.72)');
            g.addColorStop(1, 'rgba(245, 201, 83, 0)');
            ctx.fillStyle = g;
            ctx.beginPath();
            ctx.arc(0, 0, p.size * 2.2, 0, Math.PI * 2);
            ctx.fill();
            ctx.restore();
            return;
        }

        ctx.rotate(p.rot);
        const scaleX = 0.42 + 0.58 * Math.abs(Math.cos(p.flipPhase));
        ctx.scale(scaleX, 1);

        if (p.kind === 'peach_petal') {
            const s = p.size;
            const g = ctx.createLinearGradient(0, -s, 0, s);
            g.addColorStop(0, '#FFD4E0');
            g.addColorStop(0.55, '#FF8AA8');
            g.addColorStop(1, '#E8537B');
            ctx.fillStyle = g;
            ctx.beginPath();
            ctx.moveTo(0, -s);
            ctx.bezierCurveTo(s * 0.85, -s * 0.55, s * 0.78, s * 0.65, 0, s);
            ctx.bezierCurveTo(-s * 0.78, s * 0.65, -s * 0.85, -s * 0.55, 0, -s);
            ctx.closePath();
            ctx.fill();
        } else {
            // 5-petal blossom (Hoa Mai vàng or Hoa Đào hồng)
            const isMai = p.kind === 'apricot_flower';
            const r = p.size * 0.52;
            ctx.fillStyle = isMai ? '#FFD24C' : '#FFA6BD';
            for (let i = 0; i < 5; i++) {
                const ang = (i * Math.PI * 2) / 5;
                ctx.save();
                ctx.rotate(ang);
                ctx.beginPath();
                ctx.ellipse(0, -r * 0.92, r * 0.52, r * 0.82, 0, 0, Math.PI * 2);
                ctx.fill();
                ctx.restore();
            }
            ctx.fillStyle = isMai ? '#C41922' : '#FFD166';
            ctx.beginPath();
            ctx.arc(0, 0, r * 0.34, 0, Math.PI * 2);
            ctx.fill();
        }
        ctx.restore();
    },

    _loop(ts) {
        if (!this._running) return;
        this._rafId = requestAnimationFrame((t) => this._loop(t));
        if (document.hidden) {
            this._lastTime = ts;
            return;
        }
        const dt = this._lastTime ? Math.min(0.05, Math.max(0.001, (ts - this._lastTime) / 1000)) : 0.016;
        this._lastTime = ts;

        const w = window.innerWidth || 1280;
        const h = window.innerHeight || 720;
        const ctx = this._ctx;
        if (!ctx) return;
        ctx.clearRect(0, 0, w, h);

        for (let i = 0; i < this._petals.length; i++) {
            const p = this._petals[i];
            p.phase += dt * p.swayFreq;
            p.y += p.vy * dt;
            p.x += (p.vxBase + Math.sin(p.phase) * p.swayAmp) * dt;
            p.rot += p.rotSpd * dt;
            p.flipPhase += p.flipSpd * dt;

            if (p.y > h + 28 || p.x < -90 || p.x > w + 90) {
                this._petals[i] = this._spawnPetal(false);
            } else {
                this._drawPetal(ctx, p);
            }
        }
    },

    start() {
        const canvas = document.getElementById('tetPetalsCanvas');
        if (!canvas) return;
        this._canvas = canvas;
        this._ctx = canvas.getContext('2d');
        this._resize();
        if (!this._boundResize) {
            this._boundResize = () => this._resize();
            window.addEventListener('resize', this._boundResize, { passive: true });
        }
        if (!this._boundVis) {
            this._boundVis = () => { this._lastTime = 0; };
            document.addEventListener('visibilitychange', this._boundVis);
        }
        if (this._running) return;
        this._running = true;
        this._lastTime = 0;
        this._rafId = requestAnimationFrame((t) => this._loop(t));
    },

    stop() {
        this._running = false;
        if (this._rafId) {
            cancelAnimationFrame(this._rafId);
            this._rafId = null;
        }
        if (this._ctx && this._canvas) {
            this._ctx.clearRect(0, 0, this._canvas.width, this._canvas.height);
        }
    },
};

/**
 * Lightweight Banner Canvas Fireworks Engine (Gold, Crimson & Champagne Bursts)
 * Renders gently behind banner calligraphy without obscuring text; auto-pauses when hidden.
 */
const FireworksAnimation = {
    _rafId: null,
    _running: false,
    _bursts: [],
    _nextLaunchAt: 0,
    _lastTime: 0,

    _getActiveCanvas() {
        const isWb = document.body.classList.contains('storage-wallboard-active');
        const id = isWb ? 'wbTetFireworksCanvas' : 'tetBannerFireworksCanvas';
        const el = document.getElementById(id);
        if (!el) return null;
        const rect = el.getBoundingClientRect();
        if (rect.width < 60 || rect.height < 24) return null;
        return { el, rect };
    },

    _spawnBurst(w, h) {
        // Place bursts mostly left & right behind calligraphy (keep center headline super legible)
        const sidePick = Math.random();
        const cx = sidePick < 0.42
            ? w * (0.14 + Math.random() * 0.2)
            : (sidePick < 0.84 ? w * (0.64 + Math.random() * 0.2) : w * (0.4 + Math.random() * 0.2));
        const cy = h * (0.24 + Math.random() * 0.44);
        const palettes = [
            ['#FFE58F', '#FFD147', '#FFF8D6'],
            ['#FF8A80', '#FFD147', '#FFF2B2'],
            ['#FFF9EF', '#F5C953', '#FF9E64'],
        ];
        const colors = palettes[Math.floor(Math.random() * palettes.length)];
        const count = 16 + Math.floor(Math.random() * 10);
        const maxR = Math.min(h * 0.62, 54) * (0.72 + Math.random() * 0.4);
        const particles = [];
        for (let i = 0; i < count; i++) {
            const ang = (i * Math.PI * 2) / count + (Math.random() - 0.5) * 0.14;
            const spd = maxR * (0.65 + Math.random() * 0.5);
            particles.push({
                ang,
                spd,
                color: colors[i % colors.length],
                size: 1.4 + Math.random() * 1.4,
            });
        }
        this._bursts.push({ cx, cy, age: 0, life: 1.35 + Math.random() * 0.55, particles });
    },

    _loop(ts) {
        if (!this._running) return;
        this._rafId = requestAnimationFrame((t) => this._loop(t));
        if (document.hidden) {
            this._lastTime = ts;
            return;
        }
        const active = this._getActiveCanvas();
        if (!active) return;

        const { el, rect } = active;
        const dpr = Math.min(window.devicePixelRatio || 1, 2);
        const cw = Math.floor(rect.width * dpr);
        const ch = Math.floor(rect.height * dpr);
        if (el.width !== cw || el.height !== ch) {
            el.width = cw;
            el.height = ch;
        }
        const ctx = el.getContext('2d');
        if (!ctx) return;

        const dt = this._lastTime ? Math.min(0.05, Math.max(0.001, (ts - this._lastTime) / 1000)) : 0.016;
        this._lastTime = ts;

        ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
        ctx.clearRect(0, 0, rect.width, rect.height);

        if (ts >= this._nextLaunchAt && this._bursts.length < 3) {
            this._spawnBurst(rect.width, rect.height);
            this._nextLaunchAt = ts + 1100 + Math.random() * 1300;
        }

        for (let b = this._bursts.length - 1; b >= 0; b--) {
            const burst = this._bursts[b];
            burst.age += dt;
            const prog = burst.age / burst.life;
            if (prog >= 1) {
                this._bursts.splice(b, 1);
                continue;
            }
            const ease = 1 - Math.pow(1 - prog, 2.6);
            const alpha = prog < 0.2 ? (prog / 0.2) * 0.85 : Math.max(0, (1 - prog) * 0.85);
            const grav = prog * prog * 14;

            ctx.save();
            for (let i = 0; i < burst.particles.length; i++) {
                const pt = burst.particles[i];
                const px = burst.cx + Math.cos(pt.ang) * pt.spd * ease;
                const py = burst.cy + Math.sin(pt.ang) * pt.spd * ease + grav;
                const tx = burst.cx + Math.cos(pt.ang) * pt.spd * Math.max(0, ease - 0.18);
                const ty = burst.cy + Math.sin(pt.ang) * pt.spd * Math.max(0, ease - 0.18) + grav * 0.72;

                ctx.strokeStyle = pt.color;
                ctx.globalAlpha = alpha * 0.6;
                ctx.lineWidth = pt.size * 0.8;
                ctx.beginPath();
                ctx.moveTo(tx, ty);
                ctx.lineTo(px, py);
                ctx.stroke();

                ctx.fillStyle = pt.color;
                ctx.globalAlpha = alpha;
                ctx.beginPath();
                ctx.arc(px, py, pt.size, 0, Math.PI * 2);
                ctx.fill();
            }
            ctx.restore();
        }
    },

    start() {
        if (this._running) return;
        this._running = true;
        this._bursts = [];
        this._nextLaunchAt = 0;
        this._lastTime = 0;
        this._rafId = requestAnimationFrame((t) => this._loop(t));
    },

    stop() {
        this._running = false;
        if (this._rafId) {
            cancelAnimationFrame(this._rafId);
            this._rafId = null;
        }
        this._bursts = [];
        ['wbTetFireworksCanvas', 'tetBannerFireworksCanvas'].forEach((id) => {
            const c = document.getElementById(id);
            if (c) {
                const ctx = c.getContext('2d');
                if (ctx) ctx.clearRect(0, 0, c.width, c.height);
            }
        });
    },
};

const TetDecorations = {
    mountDecorations() {
        TetBackground.mount();
        const layer = document.getElementById('tetDecorLayer');
        if (!layer || layer.dataset.populated === 'true') return;
        layer.dataset.populated = 'true';
        layer.innerHTML = (
            PeachBlossomDecoration.render()
            + ApricotBlossomDecoration.render()
            + LanternDecoration.render()
            + TetCloudDecoration.render()
        );
    },

    mountAmbientBlossomsAndGoldDust() {
        FallingPetals.start();
    },
};

const TetThemeProvider = {
    _lastCfg: null,

    isMasterEnabled() {
        return typeof TET_THEME_ENABLED === 'undefined' ? true : Boolean(TET_THEME_ENABLED);
    },

    apply(rawCfg, options = {}) {
        const cfg = { ...DEFAULT_APPEARANCE_CFG, ...(rawCfg || {}) };
        this._lastCfg = cfg;
        const html = document.documentElement;
        const isTet = this.isMasterEnabled() && cfg.theme_id === 'tet_2027';
        const isWallboard = document.body.classList.contains('storage-wallboard-active');
        const allowInCurrentView = isTet && (!isWallboard || cfg.apply_wallboard);

        const bannerOn = isTet && cfg.show_banner && !AppearanceState.bannerDismissed;
        const petalsOn = allowInCurrentView && cfg.show_petals;
        const decorOn = isTet && cfg.show_decorations !== false;

        html.setAttribute('data-ui-theme', isTet ? 'tet_2027' : 'default');
        html.setAttribute('data-tet-banner', bannerOn ? 'true' : 'false');
        html.setAttribute('data-tet-petals', isTet && cfg.show_petals ? 'true' : 'false');
        html.setAttribute('data-tet-decor', decorOn ? 'true' : 'false');
        html.setAttribute('data-tet-wallboard', isTet && cfg.apply_wallboard ? 'true' : 'false');

        if (decorOn) {
            TetDecorations.mountDecorations();
        }
        if (petalsOn) {
            FallingPetals.start();
        } else {
            FallingPetals.stop();
        }
        if (allowInCurrentView && bannerOn) {
            FireworksAnimation.start();
        } else {
            FireworksAnimation.stop();
        }

        TetGreetingBanner.sync(cfg);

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
    },

    onWallboardChange() {
        if (this._lastCfg) {
            this.apply(this._lastCfg, { rerenderDashboard: false });
        }
    },
};

function _ensureTetDecorations() {
    TetDecorations.mountDecorations();
}

function _ensureTetBlossomPetals() {
    FallingPetals.start();
}

function applyAppearanceConfig(rawCfg, options = {}) {
    TetThemeProvider.apply(rawCfg, options);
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
