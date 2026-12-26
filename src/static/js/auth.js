/**
 * Enterprise NVR Management System - Authentication & RBAC Module
 */

function hasRole(allowedRoles) {
    if (!AppState.currentUser) return false;
    return allowedRoles.includes(AppState.currentUser.role);
}

function showAuthView() {
    const authView = document.getElementById('authView');
    const appView = document.getElementById('appView');
    if (authView) {
        authView.classList.remove('hidden');
        authView.style.display = 'flex';
    }
    if (appView) {
        appView.classList.add('hidden');
        appView.style.display = 'none';
    }
    document.body.style.overflow = 'hidden';
}

function showAppView() {
    const authView = document.getElementById('authView');
    const appView = document.getElementById('appView');
    if (authView) {
        authView.classList.add('hidden');
        authView.style.display = 'none';
    }
    if (appView) {
        appView.classList.remove('hidden');
        appView.style.display = 'flex';
    }
    document.body.style.overflow = '';
    applyRbacUI();
}

// =============================================================================
// Silent Sliding Session Keep-Alive (24/7 Wallboard resilience + strict security)
// =============================================================================
let _sessionKeepAliveTimer = null;
let _sessionRefreshPromise = null;
let _sessionListenersBound = false;

function _parseJwtPayload(token) {
    if (!token || typeof token !== 'string') return null;
    const parts = token.split('.');
    if (parts.length !== 3) return null;
    try {
        let base64 = parts[1].replace(/-/g, '+').replace(/_/g, '/');
        while (base64.length % 4 !== 0) base64 += '=';
        return JSON.parse(atob(base64));
    } catch {
        return null;
    }
}

function _shouldRefreshSessionToken(token) {
    const payload = _parseJwtPayload(token);
    if (!payload || !payload.exp) return false;
    const nowSec = Date.now() / 1000;
    const remainingSec = Number(payload.exp) - nowSec;
    if (remainingSec <= 0) return false;

    const iatSec = Number(payload.iat) || 0;
    const totalSec = (payload.exp > iatSec && iatSec > 0)
        ? (Number(payload.exp) - iatSec)
        : (480 * 60);
    // Refresh silently once <=35% lifetime remains (gives ~2h48m retry buffer on 8h tokens)
    const thresholdSec = Math.min(totalSec * 0.5, Math.max(totalSec * 0.35, 60));
    return remainingSec <= thresholdSec;
}

async function refreshSessionToken(force = false) {
    const sentToken = AppState.token;
    if (!sentToken) return false;
    if (!force && !_shouldRefreshSessionToken(sentToken)) return false;
    if (_sessionRefreshPromise) return _sessionRefreshPromise;

    _sessionRefreshPromise = (async () => {
        try {
            const resp = await fetch(`${API_BASE}/auth/refresh`, {
                method: 'POST',
                headers: {
                    'Accept': 'application/json',
                    'Authorization': `Bearer ${sentToken}`,
                },
            });

            if (resp.status === 401 || resp.status === 403) {
                // Only expire session if another tab has not already swapped in a newer token
                if (AppState.token === sentToken) {
                    handleSessionExpired();
                }
                return false;
            }

            if (!resp.ok) {
                console.warn(`Silent session refresh skipped (HTTP ${resp.status}); will retry.`);
                return false;
            }

            const data = await resp.json();
            if (data && data.access_token) {
                AppState.token = data.access_token;
                localStorage.setItem('nvr_access_token', data.access_token);
                if (data.user) {
                    AppState.currentUser = data.user;
                    applyRbacUI();
                }
                return true;
            }
            return false;
        } catch (err) {
            // Network outage or temporary server restart: keep Wallboard alive & retry on next tick
            console.warn('Silent session refresh temporarily unavailable; will retry:', err.message);
            return false;
        } finally {
            _sessionRefreshPromise = null;
        }
    })();

    return _sessionRefreshPromise;
}

function stopSessionKeepAlive() {
    if (_sessionKeepAliveTimer) {
        clearInterval(_sessionKeepAliveTimer);
        _sessionKeepAliveTimer = null;
    }
}

function startSessionKeepAlive() {
    stopSessionKeepAlive();
    if (!AppState.token) return;

    if (!_sessionListenersBound) {
        _sessionListenersBound = true;
        document.addEventListener('visibilitychange', () => {
            if (document.visibilityState === 'visible' && AppState.token) {
                refreshSessionToken(false);
            }
        });
        window.addEventListener('online', () => {
            if (AppState.token) {
                refreshSessionToken(false);
            }
        });
        window.addEventListener('storage', (e) => {
            if (e.key !== 'nvr_access_token') return;
            if (e.newValue && AppState.token) {
                AppState.token = e.newValue;
            } else if (!e.newValue && AppState.token) {
                clearSession();
            }
        });
    }

    // Immediate check on login/reload + lightweight 60s local expiry check
    refreshSessionToken(false);
    _sessionKeepAliveTimer = setInterval(() => {
        if (AppState.token && AppState.currentUser) {
            refreshSessionToken(false);
        }
    }, 60 * 1000);
}

function clearSession() {
    stopSessionKeepAlive();
    if (typeof exitStorageFullscreenIfActive === 'function') {
        exitStorageFullscreenIfActive();
    }
    if (typeof closeRealtimeEventStream === 'function') {
        closeRealtimeEventStream();
    }
    AppState.token = null;
    AppState.currentUser = null;
    localStorage.removeItem('nvr_access_token');
    showAuthView();
}

function handleSessionExpired() {
    clearSession();
    const errorBanner = document.getElementById('loginErrorBanner');
    if (errorBanner) {
        errorBanner.textContent = 'Phiên làm việc đã hết hạn. Vui lòng đăng nhập lại.';
        errorBanner.classList.remove('hidden');
    }
}

async function handleLoginSubmit(event) {
    event.preventDefault();
    const usernameInput = document.getElementById('loginUsername');
    const passwordInput = document.getElementById('loginPassword');
    const submitBtn = document.getElementById('loginSubmitBtn');
    const errorBanner = document.getElementById('loginErrorBanner');

    const username = usernameInput.value.trim();
    const password = passwordInput.value;

    if (!username || !password) {
        errorBanner.textContent = 'Vui lòng nhập đầy đủ tên đăng nhập và mật khẩu.';
        errorBanner.classList.remove('hidden');
        return;
    }

    submitBtn.disabled = true;
    submitBtn.innerHTML = '<i class="ph ph-spinner-gap animate-spin text-base"></i><span>Đang xác thực...</span>';
    errorBanner.classList.add('hidden');

    try {
        const data = await apiRequest('/auth/login', {
            method: 'POST',
            body: JSON.stringify({ username, password })
        });

        AppState.token = data.access_token;
        AppState.currentUser = data.user;
        localStorage.setItem('nvr_access_token', data.access_token);

        showToast(`Xin chào, ${data.user.username}! Đăng nhập thành công.`);
        showAppView();
        startSessionKeepAlive();
        if (typeof initRealtimeEventStream === 'function') {
            initRealtimeEventStream();
        }
        if (typeof loadPollingSettings === 'function') {
            loadPollingSettings();
        }

        // Default landing tab
        if (data.user.role === ROLES.USER) {
            switchTab('nvrs');
        } else {
            switchTab('dashboard');
        }
    } catch (err) {
        errorBanner.textContent = err.message || 'Tài khoản hoặc mật khẩu không chính xác.';
        errorBanner.classList.remove('hidden');
    } finally {
        submitBtn.disabled = false;
        submitBtn.innerHTML = '<span>Đăng Nhập Hệ Thống</span><i class="ph ph-arrow-right text-sm"></i>';
    }
}

function togglePasswordVisibility(inputId = 'loginPassword', iconId = 'passwordToggleIcon') {
    const passwordInput = document.getElementById(inputId);
    const eyeIcon = document.getElementById(iconId);
    if (!passwordInput) return;
    if (passwordInput.type === 'password') {
        passwordInput.type = 'text';
        if (eyeIcon) eyeIcon.className = 'ph ph-eye-slash text-amber-400 text-base';
    } else {
        passwordInput.type = 'password';
        if (eyeIcon) eyeIcon.className = 'ph ph-eye text-base';
    }
}

function logout() {
    const isLight = document.documentElement.classList.contains('light');
    Swal.fire({
        title: 'Xác nhận đăng xuất?',
        text: 'Bạn sẽ quay lại màn hình đăng nhập hệ thống.',
        icon: 'question',
        showCancelButton: true,
        confirmButtonColor: '#d97706',
        cancelButtonColor: isLight ? '#64748b' : '#272b36',
        confirmButtonText: 'Đăng xuất',
        cancelButtonText: 'Hủy',
        background: isLight ? '#ffffff' : '#101216',
        color: isLight ? '#111317' : '#f4f4f6',
    }).then(async (result) => {
        if (result.isConfirmed) {
            const activeToken = AppState.token;
            if (activeToken) {
                try {
                    await fetch(`${API_BASE}/auth/logout`, {
                        method: 'POST',
                        headers: {
                            'Accept': 'application/json',
                            'Authorization': `Bearer ${activeToken}`,
                        },
                        keepalive: true,
                    });
                } catch {
                    // Proceed with client-side session cleanup even if server is unreachable
                }
            }
            clearSession();
            showToast('Đã đăng xuất an toàn');
        }
    });
}

function applyRbacUI() {
    const user = AppState.currentUser;
    if (!user) return;

    // Sidebar User Profile
    const userNameEl = document.getElementById('sidebarUserName');
    const userRoleEl = document.getElementById('sidebarUserRole');
    if (userNameEl) userNameEl.textContent = user.username;
    if (userRoleEl) {
        userRoleEl.textContent = user.role;
        userRoleEl.className = 'badge text-[9px] mt-0.5 ';
        if (user.role === ROLES.SUPER_ADMIN) {
            userRoleEl.classList.add('bg-amber-500/15', 'text-amber-300', 'border-amber-500/30');
        } else if (user.role === ROLES.ADMIN) {
            userRoleEl.classList.add('bg-sky-500/15', 'text-sky-300', 'border-sky-500/30');
        } else if (user.role === ROLES.MANAGER) {
            userRoleEl.classList.add('bg-emerald-500/15', 'text-emerald-300', 'border-emerald-500/30');
        } else {
            userRoleEl.classList.add('bg-slate-500/15', 'text-slate-300', 'border-slate-500/30');
        }
    }

    // Role-based Navigation Tabs Visibility
    const navDashboard = document.getElementById('navItemDashboard');
    const navNvrs = document.getElementById('navItemNvrs');
    const navCameras = document.getElementById('navItemCameras');
    const navShifts = document.getElementById('navItemShifts');
    const navLogs = document.getElementById('navItemLogs');
    const navSettings = document.getElementById('navItemSettings');
    const navAppearance = document.getElementById('navItemAppearance');
    const navUsers = document.getElementById('navItemUsers');
    const btnAddNvr = document.getElementById('btnAddNvr');
    const btnNvrsBulkCreds = document.getElementById('btnNvrsBulkCreds');
    const btnNvrsRefreshAll = document.getElementById('btnNvrsRefreshAll');
    const btnDashRefreshAllNvrs = document.getElementById('btnDashRefreshAllNvrs');

    if (navCameras) navCameras.classList.remove('hidden');

    if (hasRole([ROLES.SUPER_ADMIN])) {
        if (navDashboard) navDashboard.classList.remove('hidden');
        if (navNvrs) navNvrs.classList.remove('hidden');
        if (navShifts) navShifts.classList.remove('hidden');
        if (navLogs) navLogs.classList.remove('hidden');
        if (navSettings) navSettings.classList.remove('hidden');
        if (navAppearance) navAppearance.classList.remove('hidden');
        if (navUsers) navUsers.classList.remove('hidden');
        if (btnAddNvr) btnAddNvr.classList.remove('hidden');
        if (btnNvrsBulkCreds) btnNvrsBulkCreds.classList.remove('hidden');
        if (btnNvrsRefreshAll) btnNvrsRefreshAll.classList.remove('hidden');
        if (btnDashRefreshAllNvrs) btnDashRefreshAllNvrs.classList.remove('hidden');
    } else if (hasRole([ROLES.ADMIN])) {
        if (navDashboard) navDashboard.classList.remove('hidden');
        if (navNvrs) navNvrs.classList.remove('hidden');
        if (navShifts) navShifts.classList.remove('hidden');
        if (navLogs) navLogs.classList.remove('hidden');
        if (navSettings) navSettings.classList.remove('hidden');
        if (navAppearance) navAppearance.classList.remove('hidden');
        if (navUsers) navUsers.classList.add('hidden');
        if (btnAddNvr) btnAddNvr.classList.remove('hidden');
        if (btnNvrsBulkCreds) btnNvrsBulkCreds.classList.remove('hidden');
        if (btnNvrsRefreshAll) btnNvrsRefreshAll.classList.remove('hidden');
        if (btnDashRefreshAllNvrs) btnDashRefreshAllNvrs.classList.remove('hidden');
    } else if (hasRole([ROLES.MANAGER])) {
        if (navDashboard) navDashboard.classList.remove('hidden');
        if (navNvrs) navNvrs.classList.remove('hidden');
        if (navShifts) navShifts.classList.remove('hidden');
        if (navLogs) navLogs.classList.remove('hidden');
        if (navSettings) navSettings.classList.add('hidden');
        if (navAppearance) navAppearance.classList.add('hidden');
        if (navUsers) navUsers.classList.add('hidden');
        if (btnAddNvr) btnAddNvr.classList.add('hidden');
        if (btnNvrsBulkCreds) btnNvrsBulkCreds.classList.add('hidden');
        if (btnNvrsRefreshAll) btnNvrsRefreshAll.classList.remove('hidden');
        if (btnDashRefreshAllNvrs) btnDashRefreshAllNvrs.classList.remove('hidden');
    } else {
        // Read-only User
        if (navDashboard) navDashboard.classList.add('hidden');
        if (navNvrs) navNvrs.classList.remove('hidden');
        if (navShifts) navShifts.classList.add('hidden');
        if (navLogs) navLogs.classList.add('hidden');
        if (navSettings) navSettings.classList.add('hidden');
        if (navAppearance) navAppearance.classList.add('hidden');
        if (navUsers) navUsers.classList.add('hidden');
        if (btnAddNvr) btnAddNvr.classList.add('hidden');
        if (btnNvrsBulkCreds) btnNvrsBulkCreds.classList.add('hidden');
        if (btnNvrsRefreshAll) btnNvrsRefreshAll.classList.add('hidden');
        if (btnDashRefreshAllNvrs) btnDashRefreshAllNvrs.classList.add('hidden');
    }

    // Sync Mobile Bottom Dock visibility with RBAC
    const isReadOnlyUser = !hasRole([ROLES.SUPER_ADMIN, ROLES.ADMIN, ROLES.MANAGER]);
    document.querySelectorAll('#mobileBottomNav [data-mobile-tab="dashboard"], #mobileBottomNav [data-mobile-tab="shifts"]').forEach(btn => {
        btn.classList.toggle('hidden', isReadOnlyUser);
    });

    if (typeof _applyCamMonitorRoleControls === 'function') {
        _applyCamMonitorRoleControls();
    }
}

