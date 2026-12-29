/**
 * Enterprise NVR Management System - Config & State
 */

const API_BASE = '/api/v1';

// Master feature switch for Seasonal Tết 2027 Theme (set false to force normal enterprise UI)
const TET_THEME_ENABLED = true;

const AppState = {
    token: localStorage.getItem('nvr_access_token') || null,
    currentUser: null,
    currentTab: 'dashboard',
    nvrs: [],
    logs: [],
    users: [],
    dashboardStats: null,
    charts: {
        nvrStatus: null,
        channelLoss: null,
    },
    autoRefreshInterval: null,
    countdownInterval: null,
    countdownSeconds: 30,
};

const ROLES = {
    SUPER_ADMIN: 'SUPER_ADMIN',
    ADMIN: 'ADMIN',
    MANAGER: 'MANAGER',
    USER: 'USER',
};

