/**
 * Enterprise NVR Management System - API Client Wrapper
 * Supports both standard fetch options object: apiRequest('/endpoint', { method: 'POST', body: ... })
 * and convenient shorthand syntax: apiRequest('/endpoint', 'POST', payload)
 */

async function apiRequest(endpoint, options = {}, maybeBody = null) {
    let fetchOptions = {};
    if (typeof options === 'string') {
        fetchOptions.method = options.toUpperCase();
        if (maybeBody !== null && maybeBody !== undefined) {
            fetchOptions.body = (typeof maybeBody === 'string' || maybeBody instanceof FormData)
                ? maybeBody
                : JSON.stringify(maybeBody);
        }
    } else if (typeof options === 'object' && options !== null) {
        fetchOptions = { ...options };
        if (fetchOptions.body && typeof fetchOptions.body === 'object' && !(fetchOptions.body instanceof FormData)) {
            fetchOptions.body = JSON.stringify(fetchOptions.body);
        }
    }

    const url = `${API_BASE}${endpoint}`;
    const headers = {
        'Accept': 'application/json',
        ...(fetchOptions.headers || {})
    };

    if (AppState.token) {
        headers['Authorization'] = `Bearer ${AppState.token}`;
    }

    if (fetchOptions.body && !(fetchOptions.body instanceof FormData)) {
        headers['Content-Type'] = 'application/json';
    }

    try {
        const response = await fetch(url, {
            ...fetchOptions,
            headers
        });

        if (response.status === 401) {
            handleSessionExpired();
            throw new Error('Phiên đăng nhập đã hết hạn. Vui lòng đăng nhập lại.');
        }

        if (response.status === 204) {
            return null;
        }

        const rawText = await response.text();
        let data = null;
        if (rawText) {
            try {
                data = JSON.parse(rawText);
            } catch {
                data = null;
            }
        }

        if (!response.ok) {
            const errorMsg = (data && (data.detail || (data.error && data.error.message)))
                || (rawText && rawText.trim().length <= 160 && !rawText.trim().startsWith('<') ? rawText.trim() : null)
                || `Máy chủ phản hồi lỗi (HTTP ${response.status})`;
            throw new Error(errorMsg);
        }

        return data;
    } catch (err) {
        console.error(`API Error on [${fetchOptions.method || 'GET'}] ${endpoint}:`, err);
        throw err;
    }
}
