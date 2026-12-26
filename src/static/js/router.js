/**
 * Enterprise NVR Management System - View Router & Dynamic Template Loader
 * Decouples views and components into modular HTML files.
 */
const ViewRouter = {
    // Registry of core views and UI partials
    manifest: [
        { id: 'authViewMount', url: '/static/views/auth.html', replace: true },
        { id: 'sidebarMount', url: '/static/components/sidebar.html', replace: true },
        { id: 'topbarMount', url: '/static/components/topbar.html', replace: true },
        { id: 'tetBannerMount', url: '/static/components/tet-banner.html', replace: true },
        { id: 'tetFooterMount', url: '/static/components/tet-footer.html', replace: true },
        { id: 'tabPane-dashboard', url: '/static/views/dashboard.html' },
        { id: 'tabPane-nvrs', url: '/static/views/nvrs.html' },
        { id: 'tabPane-cameras', url: '/static/views/cameras.html' },
        { id: 'tabPane-shifts', url: '/static/views/shifts.html' },
        { id: 'tabPane-logs', url: '/static/views/logs.html' },
        { id: 'tabPane-settings', url: '/static/views/settings.html' },
        { id: 'tabPane-appearance', url: '/static/views/appearance.html' },
        { id: 'tabPane-users', url: '/static/views/users.html' },
        { id: 'modalsMount', url: '/static/components/modal-nvr.html', append: true },
        { id: 'modalsMount', url: '/static/components/modal-nvr-detail.html', append: true },
        { id: 'modalsMount', url: '/static/components/modal-bulk-credentials.html', append: true },
        { id: 'modalsMount', url: '/static/components/modal-camera-history.html', append: true },
        { id: 'modalsMount', url: '/static/components/modal-user.html', append: true },
        { id: 'modalsMount', url: '/static/components/modal-camera-matrix.html', append: true },
        { id: 'modalsMount', url: '/static/components/modal-seed-sample.html', append: true },
        { id: 'modalsMount', url: '/static/components/modal-polling-settings.html', append: true },
        { id: 'modalsMount', url: '/static/components/modal-gsheet-script.html', append: true },
        { id: 'modalsMount', url: '/static/components/modal-report-export.html', append: true },
    ],

    cache: new Map(),

    /**
     * Fetch HTML template with in-memory caching and cache busting
     */
    async fetchTemplate(url) {
        if (this.cache.has(url)) {
            return this.cache.get(url);
        }
        const cacheBustedUrl = `${url}?v=59`;
        const resp = await fetch(cacheBustedUrl);
        if (!resp.ok) {
            throw new Error(`Failed to load template [${url}]: HTTP ${resp.status}`);
        }
        const html = await resp.text();
        this.cache.set(url, html);
        return html;
    },

    /**
     * Mount all registered components and views into the master shell
     */
    async init() {
        const loadPromises = this.manifest.map(async (item) => {
            try {
                const html = await this.fetchTemplate(item.url);
                const container = document.getElementById(item.id);
                if (container) {
                    if (item.replace) {
                        container.outerHTML = html;
                    } else if (item.append) {
                        container.insertAdjacentHTML('beforeend', html);
                    } else {
                        container.innerHTML = html;
                    }
                }
            } catch (err) {
                console.error(`ViewRouter: error mounting [${item.id}] from ${item.url}:`, err);
            }
        });

        await Promise.all(loadPromises);
    },

    /**
     * Register & dynamically mount a new page view on demand
     * Allows adding unlimited future pages without bloating index.html!
     */
    async registerView(tabId, url, mountContainerId = 'mainContentBody') {
        let pane = document.getElementById(`tabPane-${tabId}`);
        if (!pane) {
            pane = document.createElement('div');
            pane.id = `tabPane-${tabId}`;
            pane.className = 'tab-content space-y-4';
            const container = document.getElementById(mountContainerId);
            if (container) container.appendChild(pane);
        }
        const html = await this.fetchTemplate(url);
        pane.innerHTML = html;
    }
};
