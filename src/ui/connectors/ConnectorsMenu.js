/**
 * ConnectorsMenu — Chat input '+' popover & Plugin & Connector Explorer modal.
 *
 * Single source of truth: reads & mutates ONLY the existing backend vault &
 * plugin endpoints (/api/vault/connectors, /api/vault/connectors/<id>/enabled,
 * /api/vault/oauth/<id>/{connect,status,disconnect}, /api/plugins,
 * /api/plugins/available) shared with /admin#connectors and /admin#plugins.
 *
 * Zero duplicate client-side config stores, zero hardcoded credentials, zero
 * external CDN/font dependencies.
 */
(function (root) {
    'use strict';

    // Connectors the owner creates with their agent (card, key field, button): CreateConnector.js
    const create = root && root.CreateConnectorLib
        ? root.CreateConnectorLib
        : (typeof require === 'function' ? require('./CreateConnector.js') : null);

    // Brand marks (CC0 Simple Icons paths, matching src/admin.html — brand blue/cyan/green palette).
    const BRAND_ICONS = {
        supabase: { c: '#3ECF8E', d: 'M11.9 1.036c-.015-.986-1.26-1.41-1.874-.637L.764 12.05C-.33 13.427.65 15.455 2.409 15.455h9.579l.113 7.51c.014.985 1.259 1.408 1.873.636l9.262-11.653c1.093-1.375.113-3.403-1.645-3.403h-9.642z' },
        github: { c: '#E6EDF3', d: 'M12 .297c-6.63 0-12 5.373-12 12 0 5.303 3.438 9.8 8.205 11.385.6.113.82-.258.82-.577 0-.285-.01-1.04-.015-2.04-3.338.724-4.042-1.61-4.042-1.61C4.422 18.07 3.633 17.7 3.633 17.7c-1.087-.744.084-.729.084-.729 1.205.084 1.838 1.236 1.838 1.236 1.07 1.835 2.809 1.305 3.495.998.108-.776.417-1.305.76-1.605-2.665-.3-5.466-1.332-5.466-5.93 0-1.31.465-2.38 1.235-3.22-.135-.303-.54-1.523.105-3.176 0 0 1.005-.322 3.3 1.23.96-.267 1.98-.399 3-.405 1.02.006 2.04.138 3 .405 2.28-1.552 3.285-1.23 3.285-1.23.645 1.653.24 2.873.12 3.176.765.84 1.23 1.91 1.23 3.22 0 4.61-2.805 5.625-5.475 5.92.42.36.81 1.096.81 2.22 0 1.606-.015 2.896-.015 3.286 0 .315.21.69.825.57C20.565 22.092 24 17.592 24 12.297c0-6.627-5.373-12-12-12' },
        netlify: { c: '#00C7B7', d: 'M6.49 19.04h-.23L5.13 17.9v-.23l1.73-1.71h1.2l.15.15v1.2L6.5 19.04ZM5.13 6.31V6.1l1.13-1.13h.23L8.2 6.68v1.2l-.15.15h-1.2L5.13 6.31Zm9.96 9.09h-1.65l-.14-.13v-3.83c0-.68-.27-1.2-1.1-1.23-.42 0-.9 0-1.43.02l-.07.08v4.96l-.14.14H8.9l-.13-.14V8.73l.13-.14h3.7a2.6 2.6 0 0 1 2.61 2.6v4.08l-.13.14Zm-8.37-2.44H.14L0 12.82v-1.64l.14-.14h6.58l.14.14v1.64l-.14.14Zm17.14 0h-6.58l-.14-.14v-1.64l.14-.14h6.58l.14.14v1.64l-.14.14ZM11.05 6.55V1.64l.14-.14h1.65l.14.14v4.9l-.14.14h-1.65l-.14-.13Zm0 15.81v-4.9l.14-.14h1.65l.14.13v4.91l-.14.14h-1.65l-.14-.14Z' },
        google: { c: '#4285F4', d: 'M12.48 10.92v3.28h7.84c-.24 1.84-.853 3.187-1.787 4.133-1.147 1.147-2.933 2.4-6.053 2.4-4.827 0-8.6-3.893-8.6-8.72s3.773-8.72 8.6-8.72c2.6 0 4.507 1.027 5.907 2.347l2.307-2.307C18.747 1.44 16.133 0 12.48 0 5.867 0 .307 5.387.307 12s5.56 12 12.173 12c3.573 0 6.267-1.173 8.373-3.36 2.16-2.16 2.84-5.213 2.84-7.667 0-.76-.053-1.467-.173-2.053H12.48z' },
        googleanalytics: { c: '#E37400', d: 'M22.84 2.998v17.959c0 1.59-.96 2.978-2.46 3.043a2.922 2.922 0 0 1-3.137-2.893V3.01c0-1.663 1.242-3.01 2.798-3.01 1.56 0 2.799 1.347 2.799 2.998zM14.798 11.98v8.977c0 1.622-1.26 3.043-2.798 3.043-1.56 0-2.799-1.356-2.799-2.998v-9.022c0-1.622 1.239-2.978 2.799-2.978 1.538 0 2.798 1.356 2.798 2.978zm-8.042 9.01a3.005 3.005 0 0 1-3.01 3.01A3.005 3.005 0 0 1 .736 20.99a3.005 3.005 0 0 1 3.01-3.01 3.005 3.005 0 0 1 3.01 3.01z' },
        facebook: { c: '#0866FF', d: 'M9.101 23.691v-7.98H6.627v-3.667h2.474v-1.58c0-4.085 1.848-5.978 5.858-5.978.401 0 .955.042 1.468.103a8.68 8.68 0 0 1 1.141.195v3.325a8.623 8.623 0 0 0-.653-.036 26.805 26.805 0 0 0-.733-.009c-.707 0-1.259.096-1.675.309a1.686 1.686 0 0 0-.679.622c-.258.42-.374.995-.374 1.752v1.297h3.919l-.386 2.103-.287 1.564h-3.246v8.245C19.396 23.238 24 18.179 24 12.044c0-6.627-5.373-12-12-12s-12 5.373-12 12c0 5.628 3.874 10.35 9.101 11.647Z' },
        instagram: { c: '#38BDF8', d: 'M12 0C8.74 0 8.333.015 7.053.072 5.775.132 4.905.333 4.14.63c-.789.306-1.459.717-2.126 1.384S.935 3.35.63 4.14C.333 4.905.131 5.775.072 7.053.012 8.333 0 8.74 0 12s.015 3.667.072 4.947c.06 1.277.261 2.148.558 2.913.306.788.717 1.459 1.384 2.126.667.666 1.336 1.079 2.126 1.384.766.296 1.636.499 2.913.558C8.333 23.988 8.74 24 12 24s3.667-.015 4.947-.072c1.277-.06 2.148-.262 2.913-.558.788-.306 1.459-.718 2.126-1.384.666-.667 1.079-1.335 1.384-2.126.296-.765.499-1.636.558-2.913.06-1.28.072-1.687.072-4.947s-.015-3.667-.072-4.947c-.06-1.277-.262-2.149-.558-2.913-.306-.789-.718-1.459-1.384-2.126C21.319 1.347 20.651.935 19.86.63c-.765-.297-1.636-.499-2.913-.558C15.667.012 15.26 0 12 0zm0 5.838a6.162 6.162 0 1 0 0 12.324 6.162 6.162 0 0 0 0-12.324zM12 16a4 4 0 1 1 0-8 4 4 0 0 1 0 8zm6.406-11.845a1.44 1.44 0 1 0 0 2.881 1.44 1.44 0 0 0 0-2.881z' },
        quickbooks: { c: '#2CA01C', d: 'M12 0A12 12 0 0 0 0 12a12 12 0 0 0 12 12 12 12 0 0 0 12-12A12 12 0 0 0 12 0zm.642 4.1335c.9554 0 1.7296.776 1.7296 1.7332v9.0667h1.6c1.614 0 2.9275-1.3156 2.9275-2.933 0-1.6173-1.3136-2.9333-2.9276-2.9333h-.6654V7.3334h.6654c2.5722 0 4.6577 2.0897 4.6577 4.667 0 2.5774-2.0855 4.6666-4.6577 4.6666H12.642zM7.9837 7.333h3.3291v12.533c-.9555 0-1.73-.7759-1.73-1.7332V9.0662H7.9837c-1.6146 0-2.9277 1.316-2.9277 2.9334 0 1.6175 1.3131 2.9333 2.9277 2.9333h.6654v1.7332h-.6654c-2.5725 0-4.6577-2.0892-4.6577-4.6665 0-2.5771 2.0852-4.6666 4.6577-4.6666Z' }
    };

    const ICON_BY_ID = {
        google_business: 'google',
        google_analytics: 'googleanalytics',
        google_search_console: 'google',
        facebook: 'facebook',
        instagram: 'instagram',
        quickbooks: 'quickbooks',
        supabase_connect: 'supabase',
        github: 'github',
        netlify_connect: 'netlify'
    };

    function escapeHtml(value) {
        return String(value == null ? '' : value)
            .replace(/&/g, '&amp;')
            .replace(/</g, '&lt;')
            .replace(/>/g, '&gt;')
            .replace(/"/g, '&quot;')
            .replace(/'/g, '&#39;');
    }

    function safeExternalUrl(url) {
        if (typeof url !== 'string') return '';
        const trimmed = url.trim();
        if (trimmed.startsWith('https://')) return trimmed;
        return '';
    }

    /**
     * Pure helper: normalize connector & plugin payloads from /api/vault/connectors
     * and /api/plugins{,/available} into a unified explorer dataset without
     * mutating or duplicating any backend storage.
     */
    function buildExplorerModel(connectorsList, installedPlugins, availablePlugins) {
        const connectors = (Array.isArray(connectorsList) ? connectorsList : []).map((c) => {
            const connected = Boolean(c.connected);
            const enabled = connected ? c.enabled !== false : false;
            const status = connected ? 'connected' : (c.platform_configured ? 'available' : 'guided');
            return {
                kind: 'connector',
                id: String(c.id || ''),
                name: String(c.name || c.id || ''),
                description: String(c.unlocks || c.description || ''),
                icon: String(c.icon || ICON_BY_ID[c.id] || ''),
                category: String(c.category || c.group || 'Connections'),
                provider: String(c.provider || ''),
                connected,
                enabled,
                status,
                platform_configured: Boolean(c.platform_configured),
                account: String(c.account || ''),
                account_detail: c.account_detail || null,
                connected_at: String(c.connected_at || ''),
                scopes: Array.isArray(c.scopes) ? c.scopes.map(String) : [],
                docs_url: safeExternalUrl(c.docs_url || ''),
                fills: String(c.fills || ''),
                target: c.target || null,
                custom: c.custom || null
            };
        });

        const installedIds = new Set();
        const plugins = [];
        for (const p of (Array.isArray(installedPlugins) ? installedPlugins : [])) {
            const id = String(p.id || '');
            if (!id) continue;
            installedIds.add(id);
            plugins.push({
                kind: 'plugin',
                id,
                name: String(p.name || id),
                description: String(p.description || ''),
                version: String(p.version || ''),
                pluginType: String(p.type || 'plugin'),
                category: 'Plugins',
                connected: true,
                enabled: (p.status || 'active') === 'active',
                status: 'connected',
                installed: true,
                pluginStatus: String(p.status || 'active')
            });
        }
        for (const p of (Array.isArray(availablePlugins) ? availablePlugins : [])) {
            const id = String(p.id || '');
            if (!id || installedIds.has(id)) continue;
            plugins.push({
                kind: 'plugin',
                id,
                name: String(p.name || id),
                description: String(p.description || ''),
                version: String(p.version || ''),
                pluginType: String(p.type || 'plugin'),
                category: 'Plugins',
                connected: false,
                enabled: false,
                status: 'available',
                installed: false,
                pluginStatus: 'available'
            });
        }

        const categories = ['All', 'Connected'];
        const seen = new Set(categories);
        for (const c of connectors) {
            if (!seen.has(c.category)) {
                seen.add(c.category);
                categories.push(c.category);
            }
        }
        if (plugins.length > 0 && !seen.has('Plugins')) {
            categories.push('Plugins');
        }

        return { connectors, plugins, all: connectors.concat(plugins), categories };
    }

    function filterExplorerItems(model, category, query) {
        const q = String(query || '').trim().toLowerCase();
        const cat = category || 'All';
        return (model.all || []).filter((item) => {
            if (cat === 'Connected' && !item.connected) return false;
            if (cat !== 'All' && cat !== 'Connected' && item.category !== cat) return false;
            if (!q) return true;
            const hay = [
                item.name,
                item.id,
                item.description,
                item.category,
                item.provider || '',
                item.pluginType || '',
                (item.scopes || []).join(' ')
            ].join(' ').toLowerCase();
            return hay.indexOf(q) !== -1;
        });
    }

    function groupConnectorsTree(model) {
        const groups = new Map();
        for (const c of (model.connectors || [])) {
            if (!groups.has(c.category)) groups.set(c.category, []);
            groups.get(c.category).push(c);
        }
        if ((model.plugins || []).length > 0) {
            groups.set('Plugins', model.plugins);
        }
        return Array.from(groups.entries()).map(([name, items]) => ({ name, items }));
    }

    function createConnectorsMenu(deps) {
        const env = deps || {};
        const win = env.window || (typeof window !== 'undefined' ? window : null);
        const doc = env.document || (typeof document !== 'undefined' ? document : null);
        const fetchImpl = env.fetch || (win && win.fetch ? win.fetch.bind(win) : null);

        const ctrl = {
            model: buildExplorerModel([], [], []),
            relayOrigin: '',
            loaded: false,
            loading: false,
            authDenied: false,
            errorMessage: '',
            menuOpen: false,
            treeOpen: false,
            modalOpen: false,
            activeCategory: 'All',
            searchQuery: '',
            drawerKey: null, // "connector:<id>" or "plugin:<id>"
            expandedGroups: {},
            _pendingOAuthId: null,
            _pollTimer: null,
            _busyIds: {},
            _initialized: false,

            cancelPendingOAuth() {
                this._pendingOAuthId = null;
                if (this._pollTimer) {
                    clearTimeout(this._pollTimer);
                    this._pollTimer = null;
                }
            },

            async _getAuthHeaders(extra) {
                const headers = Object.assign({}, extra || {});
                try {
                    let token = null;
                    if (env.getToken) {
                        token = await env.getToken();
                    } else if (win && win.AuthModule && typeof win.AuthModule.getToken === 'function') {
                        token = await win.AuthModule.getToken();
                    } else if (win && win.Clerk && win.Clerk.session) {
                        token = await win.Clerk.session.getToken();
                    }
                    if (token && !headers.Authorization) {
                        headers.Authorization = 'Bearer ' + token;
                    }
                } catch (_) {
                    /* fall through to cookie/local mode */
                }
                return headers;
            },

            async _api(url, opts) {
                if (!fetchImpl) throw new Error('fetch unavailable');
                const o = Object.assign({ credentials: 'same-origin' }, opts || {});
                o.headers = await this._getAuthHeaders(o.headers);
                return fetchImpl(url, o);
            },

            init() {
                if (!doc || this._initialized) return;
                this._initialized = true;
                this._ensureContainers();
                this._wireEvents();
                this.refresh({ silent: true });
            },

            _ensureContainers() {
                if (!doc) return;
                if (!doc.getElementById('cm-popover')) {
                    const pop = doc.createElement('div');
                    pop.id = 'cm-popover';
                    pop.className = 'cm-popover';
                    pop.setAttribute('role', 'menu');
                    pop.setAttribute('aria-label', 'Tools and connectors menu');
                    doc.body.appendChild(pop);
                }
                if (!doc.getElementById('cm-explorer-modal')) {
                    const modal = doc.createElement('div');
                    modal.id = 'cm-explorer-modal';
                    modal.className = 'cm-modal-backdrop';
                    modal.setAttribute('role', 'dialog');
                    modal.setAttribute('aria-modal', 'true');
                    modal.setAttribute('aria-labelledby', 'cm-modal-title');
                    doc.body.appendChild(modal);
                }
            },

            _wireEvents() {
                if (!doc || !win) return;
                const plusBtn = doc.getElementById('tp-plus-btn');
                if (plusBtn) {
                    plusBtn.addEventListener('click', (e) => {
                        e.preventDefault();
                        e.stopPropagation();
                        this.toggleMenu();
                    });
                }

                const chipsBar = doc.getElementById('tp-active-connectors');
                if (chipsBar) {
                    chipsBar.addEventListener('click', (e) => {
                        const btn = e.target.closest('[data-cm-pause]');
                        if (btn) {
                            e.preventDefault();
                            this.setConnectorEnabled(btn.getAttribute('data-cm-pause'), false);
                        }
                    });
                }

                doc.addEventListener('click', (e) => {
                    if (!this.menuOpen) return;
                    const pop = doc.getElementById('cm-popover');
                    const btn = doc.getElementById('tp-plus-btn');
                    if (pop && pop.contains(e.target)) return;
                    if (btn && btn.contains(e.target)) return;
                    this.closeMenu();
                });

                doc.addEventListener('keydown', (e) => {
                    if (e.key !== 'Escape') return;
                    if (this.drawerKey) {
                        this.drawerKey = null;
                        this.renderModal();
                    } else if (this.modalOpen) {
                        this.closeExplorer();
                    } else if (this.menuOpen) {
                        this.closeMenu();
                    }
                });

                // OAuth popup callback listener (same protocol as src/admin.html)
                win.addEventListener('message', (e) => {
                    if (e.origin !== win.location.origin && (!this.relayOrigin || e.origin !== this.relayOrigin)) return;
                    if (!e.data || e.data.type !== 'oauth_callback' || !this._pendingOAuthId) return;
                    this._pendingOAuthId = null;
                    if (e.data.status === 'success') {
                        this._toast('Connected' + (e.data.message ? ': ' + e.data.message : ''));
                    } else {
                        this._toast('Could not connect: ' + (e.data.message || 'unknown error'), true);
                    }
                    this.refresh();
                });

                doc.addEventListener('visibilitychange', () => {
                    if (doc.visibilityState === 'visible' && this._pendingOAuthId) {
                        this.refresh({ silent: true });
                    }
                });

                win.addEventListener('resize', () => {
                    if (this.menuOpen) this._positionPopover();
                });
            },

            async refresh(opts) {
                const silent = Boolean(opts && opts.silent);
                if (this.loading) return this.model;
                this.loading = true;
                this.errorMessage = '';
                try {
                    const [cxRes, plRes, avRes] = await Promise.all([
                        this._api('/api/vault/connectors').catch(() => null),
                        this._api('/api/plugins').catch(() => null),
                        this._api('/api/plugins/available').catch(() => null)
                    ]);

                    if (cxRes && (cxRes.status === 401 || cxRes.status === 403)) {
                        this.authDenied = true;
                        this.loaded = true;
                        this.model = buildExplorerModel([], [], []);
                    } else if (!cxRes || !cxRes.ok) {
                        this.authDenied = false;
                        this.errorMessage = 'Could not load connectors (' + (cxRes ? cxRes.status : 'offline') + ')';
                        if (!silent) this._toast(this.errorMessage, true);
                    } else {
                        this.authDenied = false;
                        const cxData = await cxRes.json();
                        const plData = plRes && plRes.ok ? await plRes.json() : { plugins: [] };
                        const avData = avRes && avRes.ok ? await avRes.json() : { plugins: [] };
                        this.relayOrigin = cxData.relay_origin || '';
                        this.removedConnectors = Array.isArray(cxData.removed) ? cxData.removed : [];
                        if (cxData.custom_error) this._toast(cxData.custom_error, true);
                        this.model = buildExplorerModel(cxData.connectors || [], plData.plugins || [], avData.plugins || []);
                        this.loaded = true;
                    }
                } catch (err) {
                    this.errorMessage = err && err.message ? err.message : 'Failed to load connectors';
                    if (!silent) this._toast(this.errorMessage, true);
                } finally {
                    this.loading = false;
                    this.renderAll();
                }
                return this.model;
            },

            async setConnectorEnabled(credId, enabled) {
                if (!credId || this._busyIds[credId]) return false;
                this._busyIds[credId] = true;
                this.renderAll();
                try {
                    const r = await this._api('/api/vault/connectors/' + encodeURIComponent(credId) + '/enabled', {
                        method: 'PUT',
                        headers: { 'Content-Type': 'application/json' },
                        body: JSON.stringify({ enabled: Boolean(enabled) })
                    });
                    const d = await r.json().catch(() => ({}));
                    if (!r.ok || !d.ok) {
                        throw new Error(d.error || ('Update failed (' + r.status + ')'));
                    }
                    const target = this.model.connectors.find((c) => c.id === credId);
                    if (target) target.enabled = Boolean(d.enabled);
                    this._toast((target ? target.name : credId) + (d.enabled ? ' enabled for chat' : ' paused for chat'));
                    return true;
                } catch (err) {
                    this._toast(err.message || 'Could not toggle connector', true);
                    return false;
                } finally {
                    delete this._busyIds[credId];
                    this.renderAll();
                }
            },

            async connectOAuth(credId) {
                if (!credId) return false;
                const item = this.model.connectors.find((c) => c.id === credId);
                if (item && !item.platform_configured) {
                    this.openExplorer(null, 'connector:' + credId);
                    return false;
                }
                const popup = win && typeof win.open === 'function'
                    ? win.open('about:blank', 'ovu_oauth_popup', 'width=600,height=720,scrollbars=yes')
                    : null;
                try {
                    const r = await this._api('/api/vault/oauth/' + encodeURIComponent(credId) + '/connect');
                    const d = await r.json().catch(() => ({}));
                    if (!r.ok || !d.url) {
                        throw new Error(d.error || 'OAuth is not configured for this connector yet.');
                    }
                    this._pendingOAuthId = credId;
                    if (popup && !popup.closed) {
                        popup.location.href = d.url;
                    } else if (win) {
                        win.location.href = d.url;
                        return true;
                    }
                    this._pollOAuthStatus(credId);
                    return true;
                } catch (err) {
                    if (popup && !popup.closed) popup.close();
                    this._toast(err.message || 'Could not start OAuth flow', true);
                    return false;
                }
            },

            _pollOAuthStatus(credId) {
                if (this._pollTimer) {
                    clearTimeout(this._pollTimer);
                    this._pollTimer = null;
                }
                const started = Date.now();
                const tick = async () => {
                    this._pollTimer = null;
                    if (this._pendingOAuthId !== credId || Date.now() - started > 300000) return;
                    try {
                        const r = await this._api('/api/vault/oauth/' + encodeURIComponent(credId) + '/status');
                        const d = r.ok ? await r.json() : null;
                        if (d && d.connected && this._pendingOAuthId === credId) {
                            this.cancelPendingOAuth();
                            this._toast('Connected' + (d.account ? ': ' + d.account : ''));
                            await this.refresh();
                            return;
                        }
                    } catch (_) { /* keep polling */ }
                    if (this._pendingOAuthId === credId) {
                        this._pollTimer = setTimeout(tick, 3000);
                    }
                };
                this._pollTimer = setTimeout(tick, 3000);
            },

            async disconnectOAuth(credId) {
                if (!credId) return false;
                const item = this.model.connectors.find((c) => c.id === credId);
                const label = item ? item.name : credId;
                if (win && typeof win.confirm === 'function' && !win.confirm('Disconnect ' + label + '?')) {
                    return false;
                }
                this._busyIds[credId] = true;
                this.renderAll();
                try {
                    const r = await this._api('/api/vault/oauth/' + encodeURIComponent(credId) + '/disconnect', {
                        method: 'POST'
                    });
                    const d = await r.json().catch(() => ({}));
                    if (!r.ok || !d.ok) {
                        throw new Error(d.error || ('Could not disconnect (' + r.status + ')'));
                    }
                    this._toast('Disconnected ' + label);
                    await this.refresh();
                    return true;
                } catch (err) {
                    this._toast(err.message || 'Disconnect failed', true);
                    return false;
                } finally {
                    delete this._busyIds[credId];
                    this.renderAll();
                }
            },

            async refreshSingleStatus(credId) {
                try {
                    const r = await this._api('/api/vault/oauth/' + encodeURIComponent(credId) + '/status');
                    const d = await r.json().catch(() => ({}));
                    if (!r.ok) throw new Error(d.error || ('Status check failed (' + r.status + ')'));
                    await this.refresh({ silent: true });
                    this._toast(d.connected ? 'Status verified: Connected' : 'Status: Not connected');
                    return d;
                } catch (err) {
                    this._toast(err.message || 'Status check failed', true);
                    return null;
                }
            },

            toggleMenu() {
                if (this.menuOpen) this.closeMenu();
                else this.openMenu();
            },

            openMenu(withTree) {
                this.menuOpen = true;
                this.treeOpen = Boolean(withTree);
                if (!this.loaded && !this.loading) this.refresh({ silent: true });
                this.renderMenu();
                this._positionPopover();
            },

            closeMenu() {
                this.menuOpen = false;
                this.treeOpen = false;
                this.renderMenu();
            },

            openExplorer(category, drawerKey) {
                this.closeMenu();
                this.modalOpen = true;
                if (category) this.activeCategory = category;
                this.drawerKey = drawerKey || null;
                this.renderModal();
                this.refresh({ silent: true });
            },

            closeExplorer() {
                this.modalOpen = false;
                this.drawerKey = null;
                this.renderModal();
            },

            _positionPopover() {
                if (!doc || !win) return;
                const pop = doc.getElementById('cm-popover');
                const btn = doc.getElementById('tp-plus-btn');
                if (!pop || !btn) return;
                const rect = btn.getBoundingClientRect();
                const bottomOffset = Math.max(12, win.innerHeight - rect.top + 8);
                pop.style.bottom = bottomOffset + 'px';
                const stacked = win.innerWidth <= 760;   // as in ConnectorsMenu.css
                const estWidth = this.treeOpen ? (stacked ? 326 : 604) : 272;
                const left = Math.max(10, Math.min(rect.left, win.innerWidth - estWidth - 10));
                pop.style.left = left + 'px';
            },

            _renderLogo(item, cls) {
                const ic = BRAND_ICONS[item.icon || ICON_BY_ID[item.id] || ''];
                if (ic) {
                    return '<span class="' + cls + '" aria-hidden="true"><svg viewBox="0 0 24 24" fill="' + ic.c + '"><path d="' + ic.d + '"/></svg></span>';
                }
                const initial = escapeHtml((item.name || '?').charAt(0).toUpperCase());
                return '<span class="' + cls + '" aria-hidden="true">' + initial + '</span>';
            },

            renderAll() {
                this.renderActiveChips();
                if (this.menuOpen) {
                    this.renderMenu();
                    this._positionPopover();
                }
                if (this.modalOpen) {
                    this.renderModal();
                }
            },

            renderActiveChips() {
                if (!doc) return;
                const bar = doc.getElementById('tp-active-connectors');
                if (!bar) return;
                const active = this.model.connectors.filter((c) => c.connected && c.enabled);
                if (!active.length) {
                    bar.style.display = 'none';
                    bar.innerHTML = '';
                    return;
                }
                bar.style.display = 'flex';
                bar.innerHTML = '<span class="tp-active-connectors-label">Active:</span>' +
                    active.map((c) => (
                        '<span class="tp-conn-chip">' +
                        '<span class="tp-conn-chip-dot" aria-hidden="true"></span>' +
                        '<span>' + escapeHtml(c.name) + '</span>' +
                        '<button type="button" class="tp-conn-chip-x" data-cm-pause="' + escapeHtml(c.id) + '" title="Pause ' + escapeHtml(c.name) + '" aria-label="Pause ' + escapeHtml(c.name) + '">&times;</button>' +
                        '</span>'
                    )).join('');
            },

            renderMenu() {
                if (!doc) return;
                const pop = doc.getElementById('cm-popover');
                const btn = doc.getElementById('tp-plus-btn');
                if (btn) {
                    btn.classList.toggle('open', this.menuOpen);
                    btn.setAttribute('aria-expanded', String(this.menuOpen));
                }
                if (!pop) return;
                pop.classList.toggle('open', this.menuOpen);
                if (!this.menuOpen) return;

                const connected = this.model.connectors.filter((c) => c.connected);
                const enabled = connected.filter((c) => c.enabled);
                const isTextMode = Boolean(win && win.TranscriptPanel && win.TranscriptPanel.textMode);

                const subText = this.authDenied
                    ? 'Admin access required'
                    : (enabled.length + ' active · ' + connected.length + ' connected');

                let treeHtml = '';
                if (this.treeOpen) {
                    treeHtml = '<div class="cm-tree-panel open">' +
                        '<div class="cm-tree-header">' +
                        '<div><div class="cm-tree-title">Connectors &amp; Plugins</div>' +
                        '<div class="cm-tree-sub">Synced with OpenVoiceUI Admin Panel</div></div>' +
                        '</div>' +
                        '<div class="cm-tree-scroll">' + this._renderTreeBody(connected) + '</div>' +
                        '<div class="cm-tree-footer">' +
                        '<button type="button" class="cm-cta-btn" data-cm-open-explorer="All">' +
                        '<span>Open Plugin &amp; Connector Explorer...</span><span>&rarr;</span>' +
                        '</button></div></div>';
                }

                pop.innerHTML =
                    '<div class="cm-panel">' +
                    '<div class="cm-section-label">Quick Actions</div>' +
                    '<button type="button" class="cm-item" data-cm-action="upload" role="menuitem">' +
                    '<span class="cm-item-left"><span class="cm-item-icon" aria-hidden="true">' +
                    '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M21.44 11.05l-9.19 9.19a6 6 0 0 1-8.49-8.49l9.19-9.19a4 4 0 0 1 5.66 5.66l-9.2 9.19a2 2 0 0 1-2.83-2.83l8.49-8.48"/></svg>' +
                    '</span><span>Attach file or photo<span class="cm-item-sub">Image, PDF, document</span></span></span></button>' +
                    '<button type="button" class="cm-item" data-cm-action="toggle-mode" role="menuitemcheckbox" aria-checked="' + String(isTextMode) + '">' +
                    '<span class="cm-item-left"><span class="cm-item-icon" aria-hidden="true">' +
                    '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><rect x="2" y="4" width="20" height="16" rx="2"/><line x1="6" y1="8" x2="6.01" y2="8"/><line x1="10" y1="8" x2="10.01" y2="8"/><line x1="14" y1="8" x2="14.01" y2="8"/><line x1="7" y1="16" x2="17" y2="16"/></svg>' +
                    '</span><span>Text-only mode<span class="cm-item-sub">Mute voice replies</span></span></span>' +
                    '<span class="cm-switch' + (isTextMode ? ' on' : '') + '"></span></button>' +
                    '<button type="button" class="cm-item" data-cm-action="toggle-canvas" role="menuitem">' +
                    '<span class="cm-item-left"><span class="cm-item-icon" aria-hidden="true">' +
                    '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><rect x="3" y="3" width="18" height="18" rx="2"/><line x1="9" y1="3" x2="9" y2="21"/></svg>' +
                    '</span><span>Toggle canvas<span class="cm-item-sub">Show or hide canvas display</span></span></span></button>' +
                    '<div class="cm-divider"></div>' +
                    '<div class="cm-section-label">Tools &amp; Integrations</div>' +
                    '<button type="button" class="cm-item' + (this.treeOpen ? ' active' : '') + '" data-cm-action="toggle-tree" aria-expanded="' + String(this.treeOpen) + '">' +
                    '<span class="cm-item-left"><span class="cm-item-icon" aria-hidden="true">' +
                    '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M12 22v-5"/><path d="M9 8V2"/><path d="M15 8V2"/><path d="M18 8v5a4 4 0 0 1-4 4h-4a4 4 0 0 1-4-4V8Z"/></svg>' +
                    '</span><span>Connectors<span class="cm-item-sub">' + escapeHtml(subText) + '</span></span></span>' +
                    '<span style="display:inline-flex;align-items:center;gap:6px;">' +
                    (this.authDenied ? '' : '<span class="cm-badge">' + enabled.length + ' on</span>') +
                    '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2"><polyline points="9 18 15 12 9 6"/></svg>' +
                    '</span></button>' +
                    (this.authDenied ? '' : '<button type="button" class="cm-item cc-create-row" data-cm-action="create-connector" role="menuitem">' +
                    '<span class="cm-item-left"><span class="cm-item-icon" aria-hidden="true">' +
                    '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M12 5v14"/><path d="M5 12h14"/></svg>' +
                    '</span><span>Create a connector<span class="cm-item-sub">Your agent helps you add any app</span></span></span></button>') +
                    '<div class="cm-divider"></div>' +
                    '<button type="button" class="cm-cta-btn" data-cm-open-explorer="All">' +
                    '<span>Plugin &amp; Connector Explorer...</span>' +
                    '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2"><path d="M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6"/><polyline points="15 3 21 3 21 9"/><line x1="10" y1="14" x2="21" y2="3"/></svg>' +
                    '</button></div>' +
                    treeHtml;

                pop.onclick = (e) => this._handlePopoverClick(e);
            },

            _renderTreeBody(connected) {
                if (this.authDenied) {
                    return '<div class="cm-notice warn">Admin access is required to view or toggle vault connectors on this workspace.</div>';
                }
                if (this.errorMessage && !this.loaded) {
                    return '<div class="cm-notice warn">' + escapeHtml(this.errorMessage) + '</div>';
                }
                if (!this.loaded && this.loading) {
                    return '<div class="cm-notice">Loading connectors from OpenVoiceUI vault...</div>';
                }
                const groups = groupConnectorsTree(this.model);
                if (!groups.length) {
                    return '<div class="cm-notice">No connectors configured on this server yet. Open the Explorer or Admin Panel to configure providers.</div>';
                }

                let html = '';
                if (connected.length > 0) {
                    html += '<div class="cm-section-label">Connected Quick Switches (' + connected.length + ')</div>';
                    html += connected.map((c) => this._renderTreeLeaf(c)).join('');
                    html += '<div class="cm-divider"></div>';
                }

                html += '<div class="cm-section-label">Categories</div>';
                html += groups.map((g) => {
                    const expanded = this.expandedGroups[g.name] !== undefined
                        ? Boolean(this.expandedGroups[g.name])
                        : (g.name === groups[0].name);
                    return '<div class="cm-tree-group' + (expanded ? ' expanded' : '') + '">' +
                        '<button type="button" class="cm-tree-group-btn" data-cm-group="' + escapeHtml(g.name) + '">' +
                        '<span style="display:inline-flex;align-items:center;gap:7px;">' +
                        '<svg class="cm-tree-chevron" width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4"><polyline points="9 18 15 12 9 6"/></svg>' +
                        '<span>' + escapeHtml(g.name) + '</span></span>' +
                        '<span style="font-size:10.5px;color:#7c87a6;">' + g.items.length + '</span>' +
                        '</button><div class="cm-tree-children">' +
                        g.items.map((item) => this._renderTreeLeaf(item)).join('') +
                        '</div></div>';
                }).join('');
                return html;
            },

            _renderTreeLeaf(item) {
                const key = item.kind + ':' + item.id;
                let actionHtml = '';
                if (item.kind === 'connector') {
                    if (item.connected) {
                        const busy = Boolean(this._busyIds[item.id]);
                        actionHtml =
                            '<button type="button" class="cm-icon-btn" data-cm-detail="' + escapeHtml(key) + '" title="Details &amp; Permissions" aria-label="Details for ' + escapeHtml(item.name) + '">' +
                            '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 1 1-2.83 2.83l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 1 1-4 0v-.09A1.65 1.65 0 0 0 9 19.4a1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 1 1-2.83-2.83l.06-.06a1.65 1.65 0 0 0 .33-1.82 1.65 1.65 0 0 0-1.51-1H3a2 2 0 1 1 0-4h.09A1.65 1.65 0 0 0 4.6 9a1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 1 1 2.83-2.83l.06.06a1.65 1.65 0 0 0 1.82.33H9a1.65 1.65 0 0 0 1-1.51V3a2 2 0 1 1 4 0v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 1 1 2.83 2.83l-.06.06a1.65 1.65 0 0 0-.33 1.82V9a1.65 1.65 0 0 0 1.51 1H21a2 2 0 1 1 0 4h-.09a1.65 1.65 0 0 0-1.51 1z"/></svg></button>' +
                            '<button type="button" class="cm-switch' + (item.enabled ? ' on' : '') + '" data-cm-toggle="' + escapeHtml(item.id) + '" role="switch" aria-checked="' + String(item.enabled) + '" ' + (busy ? 'disabled ' : '') + 'aria-label="Toggle ' + escapeHtml(item.name) + '"></button>';
                    } else if (item.custom) {
                        actionHtml = '<button type="button" class="cm-mini-btn cc-btn" data-cm-detail="' + escapeHtml(key) + '">Open</button>';
                    } else if (item.platform_configured) {
                        actionHtml = '<button type="button" class="cm-mini-btn" data-cm-connect="' + escapeHtml(item.id) + '">+ Connect</button>';
                    } else {
                        actionHtml = '<button type="button" class="cm-mini-btn guided" data-cm-detail="' + escapeHtml(key) + '">Setup</button>';
                    }
                } else {
                    actionHtml = '<button type="button" class="cm-mini-btn" data-cm-detail="' + escapeHtml(key) + '">' + (item.installed ? 'Installed' : 'Details') + '</button>';
                }

                const meta = item.kind === 'connector'
                    ? (item.custom && !item.connected) ? create.rowStatus(item) : (item.connected ? (item.enabled ? ('Active · ' + (item.account || 'Connected')) : 'Connected · paused') : (item.platform_configured ? '1-click OAuth' : 'Guided setup'))
                    : (item.installed ? ('Plugin · ' + item.pluginStatus) : 'Catalog plugin');

                return '<div class="cm-leaf">' +
                    '<div class="cm-leaf-main">' +
                    this._renderLogo(item, 'cm-mini-logo') +
                    '<div style="min-width:0;">' +
                    '<div class="cm-leaf-name">' + escapeHtml(item.name) + '</div>' +
                    '<div class="cm-leaf-meta">' + escapeHtml(meta) + '</div>' +
                    '</div></div>' +
                    '<div class="cm-leaf-actions">' + actionHtml + '</div></div>';
            },

            _handlePopoverClick(e) {
                e.stopPropagation();
                const actionBtn = e.target.closest('[data-cm-action]');
                if (actionBtn) {
                    const act = actionBtn.getAttribute('data-cm-action');
                    if (act === 'upload') {
                        this.closeMenu();
                        const fileInput = doc && doc.getElementById('tp-file-input');
                        if (fileInput) fileInput.click();
                    } else if (act === 'toggle-mode') {
                        if (win && win.TranscriptPanel && typeof win.TranscriptPanel.toggleMode === 'function') {
                            win.TranscriptPanel.toggleMode();
                        }
                        this.renderMenu();
                    } else if (act === 'toggle-canvas') {
                        this.closeMenu();
                        if (win && win.CanvasControl && typeof win.CanvasControl.toggle === 'function') {
                            win.CanvasControl.toggle();
                        }
                    } else if (act === 'toggle-tree') {
                        this.treeOpen = !this.treeOpen;
                        this.renderMenu();
                        this._positionPopover();
                    } else if (act === 'create-connector') {
                        this.startCreate();
                    }
                    return;
                }

                const openExp = e.target.closest('[data-cm-open-explorer]');
                if (openExp) {
                    this.openExplorer(openExp.getAttribute('data-cm-open-explorer'));
                    return;
                }

                const grpBtn = e.target.closest('[data-cm-group]');
                if (grpBtn) {
                    const g = grpBtn.getAttribute('data-cm-group');
                    const current = this.expandedGroups[g] !== undefined ? Boolean(this.expandedGroups[g]) : false;
                    this.expandedGroups[g] = !current;
                    this.renderMenu();
                    return;
                }

                const togBtn = e.target.closest('[data-cm-toggle]');
                if (togBtn) {
                    const id = togBtn.getAttribute('data-cm-toggle');
                    const c = this.model.connectors.find((x) => x.id === id);
                    if (c) this.setConnectorEnabled(id, !c.enabled);
                    return;
                }

                const connBtn = e.target.closest('[data-cm-connect]');
                if (connBtn) {
                    this.connectOAuth(connBtn.getAttribute('data-cm-connect'));
                    return;
                }

                const detBtn = e.target.closest('[data-cm-detail]');
                if (detBtn) {
                    this.openExplorer(null, detBtn.getAttribute('data-cm-detail'));
                }
            },

            renderModal() {
                if (!doc) return;
                const rootEl = doc.getElementById('cm-explorer-modal');
                if (!rootEl) return;
                rootEl.classList.toggle('open', this.modalOpen);
                if (!this.modalOpen) return;

                const items = filterExplorerItems(this.model, this.activeCategory, this.searchQuery);
                const sidebarHtml = this.model.categories.map((cat) => {
                    const count = filterExplorerItems(this.model, cat, '').length;
                    return '<button type="button" class="cm-cat-btn' + (this.activeCategory === cat ? ' active' : '') + '" data-cm-cat="' + escapeHtml(cat) + '">' +
                        '<span>' + escapeHtml(cat) + '</span>' +
                        '<span class="cm-cat-count">' + count + '</span></button>';
                }).join('');

                let gridHtml = '';
                if (this.authDenied) {
                    gridHtml = '<div class="cm-notice warn">Admin access is required to manage connectors and plugins on this workspace.</div>';
                } else if (!items.length) {
                    gridHtml = '<div class="cm-notice">No connectors or plugins match your current filter.</div>';
                } else {
                    gridHtml = '<div class="cm-grid">' + items.map((it) => this._renderExplorerCard(it)).join('') + '</div>';
                }
                gridHtml += this._ccRemovedHtml();

                const drawerHtml = this._renderDetailDrawer();

                rootEl.innerHTML =
                    '<div class="cm-modal">' +
                    '<div class="cm-modal-header">' +
                    '<div><div class="cm-modal-title-row">' +
                    '<h2 id="cm-modal-title">Plugin &amp; Connector Explorer</h2>' +
                    '<span class="cm-sync-pill">Synced with OpenVoiceUI Admin Panel</span>' +
                    '</div><p class="cm-modal-sub">Single source of truth backed by /api/vault and /api/plugins</p></div>' +
                    '<div class="cm-modal-controls">' +
                    (this.authDenied ? '' : '<button type="button" class="cm-btn primary cc-btn" data-cc-create="1">Create a connector</button>') +
                    '<input type="search" class="cm-search-input" id="cm-modal-search" placeholder="Search connectors or plugins..." value="' + escapeHtml(this.searchQuery) + '">' +
                    '<a class="cm-btn" href="/admin#connectors" target="_blank" rel="noopener noreferrer">Admin Panel</a>' +
                    '<button type="button" class="cm-btn" data-cm-refresh="1">Refresh</button>' +
                    '<button type="button" class="cm-close-btn" data-cm-close-modal="1" aria-label="Close Explorer">&times;</button>' +
                    '</div></div>' +
                    '<div class="cm-modal-body">' +
                    '<nav class="cm-sidebar" aria-label="Explorer categories">' + sidebarHtml + '</nav>' +
                    '<div class="cm-grid-wrap">' + gridHtml + '</div>' +
                    drawerHtml +
                    '</div></div>';

                const searchEl = doc.getElementById('cm-modal-search');
                if (searchEl) {
                    searchEl.addEventListener('input', () => {
                        this.searchQuery = searchEl.value;
                        const curPos = searchEl.selectionStart;
                        this.renderModal();
                        const nextSearch = doc.getElementById('cm-modal-search');
                        if (nextSearch) {
                            nextSearch.focus();
                            if (typeof curPos === 'number') nextSearch.setSelectionRange(curPos, curPos);
                        }
                    });
                }

                rootEl.onclick = (e) => {
                    if (e.target === rootEl) {
                        this.closeExplorer();
                        return;
                    }
                    this._handleModalClick(e);
                };
            },

            _renderExplorerCard(item) {
                const key = item.kind + ':' + item.id;
                const statusLabel = item.kind === 'plugin'
                    ? (item.installed ? 'Installed' : 'Catalog')
                    : (item.custom && create.rowStatus(item)) ? create.rowStatus(item) : (item.connected ? (item.enabled ? 'Connected' : 'Paused') : (item.platform_configured ? 'Available' : 'Guided Setup'));
                const pillCls = item.connected ? 'connected' : (item.status === 'guided' ? 'guided' : 'available');

                let footerLeft = '';
                if (item.kind === 'connector') {
                    if (item.connected) {
                        const busy = Boolean(this._busyIds[item.id]);
                        footerLeft = '<label class="cm-toggle-label">' +
                            '<button type="button" class="cm-switch' + (item.enabled ? ' on' : '') + '" data-cm-toggle="' + escapeHtml(item.id) + '" role="switch" aria-checked="' + String(item.enabled) + '" ' + (busy ? 'disabled ' : '') + 'aria-label="Toggle ' + escapeHtml(item.name) + '"></button>' +
                            '<span>' + (item.enabled ? 'Active in chat' : 'Paused') + '</span></label>';
                    } else if (item.custom) {
                        footerLeft = '';
                    } else if (item.platform_configured) {
                        footerLeft = '<button type="button" class="cm-btn primary" data-cm-connect="' + escapeHtml(item.id) + '">Connect</button>';
                    } else {
                        footerLeft = '<button type="button" class="cm-btn guided" data-cm-detail="' + escapeHtml(key) + '">Setup Guide</button>';
                    }
                } else {
                    footerLeft = '<a class="cm-btn" href="/admin#plugins" target="_blank" rel="noopener noreferrer">' + (item.installed ? 'Configure in Admin' : 'Install in Admin') + '</a>';
                }

                return '<article class="cm-card' + (item.connected ? ' connected' : '') + '">' +
                    '<div><div class="cm-card-top"><div class="cm-card-id">' +
                    this._renderLogo(item, 'cm-card-logo') +
                    '<div style="min-width:0;"><div class="cm-card-name">' + escapeHtml(item.name) + '</div>' +
                    '<div class="cm-card-sub">' + escapeHtml(item.kind === 'plugin' ? ('Plugin · v' + (item.version || '1.0')) : item.category) + '</div>' +
                    '</div></div>' +
                    '<span class="cm-status-pill ' + pillCls + '">' + escapeHtml(statusLabel) + '</span></div>' +
                    '<p class="cm-card-desc" style="margin-top:9px;">' + escapeHtml(item.description) + '</p>' +
                    (item.kind === 'connector' && item.connected
                        ? '<div class="cm-card-account" style="margin-top:8px;">' + escapeHtml(item.account || 'Connected') + '</div>'
                        : '') +
                    '</div><div class="cm-card-footer">' + footerLeft +
                    '<button type="button" class="cm-btn' + (item.custom ? ' cc-btn' : '') + '" data-cm-detail="' + escapeHtml(key) + '">' + (item.custom && !item.connected ? 'Open' : 'Details') + '</button>' +
                    '</div></article>';
            },

            _findByKey(key) {
                if (!key) return null;
                const sep = key.indexOf(':');
                if (sep === -1) return null;
                const kind = key.slice(0, sep);
                const id = key.slice(sep + 1);
                const list = kind === 'plugin' ? this.model.plugins : this.model.connectors;
                return list.find((x) => x.id === id) || null;
            },

            _renderDetailDrawer() {
                const item = this._findByKey(this.drawerKey);
                if (!item) return '<aside class="cm-drawer" aria-hidden="true"></aside>';

                let body = '<div class="cm-vault-banner"><strong>Synced with OpenVoiceUI Admin Panel</strong><br>' +
                    (item.kind === 'connector'
                        ? 'State reads and writes /api/vault directly. Disconnecting revokes upstream best-effort and archives the token without deletion.'
                        : 'Plugin install and container configuration are managed through the Admin Panel /api/plugins endpoints.') +
                    '</div>';

                if (item.custom) {
                    body = this._ccDrawerBody(item);
                } else if (item.kind === 'connector') {
                    body += '<div class="cm-kv-grid">' +
                        '<div class="cm-kv"><div class="cm-kv-k">Status</div><div class="cm-kv-v">' +
                        (item.connected ? (item.enabled ? 'Connected · Active' : 'Connected · Paused') : (item.platform_configured ? 'Not Connected' : 'Platform Setup Needed')) +
                        '</div></div>' +
                        '<div class="cm-kv"><div class="cm-kv-k">Category</div><div class="cm-kv-v">' + escapeHtml(item.category) + '</div></div>' +
                        '<div class="cm-kv" style="grid-column:1 / -1;"><div class="cm-kv-k">Connected Account</div><div class="cm-kv-v">' +
                        escapeHtml(item.account || 'Not linked') + '</div></div>' +
                        (item.connected_at ? '<div class="cm-kv" style="grid-column:1 / -1;"><div class="cm-kv-k">Connected At</div><div class="cm-kv-v">' + escapeHtml(item.connected_at) + '</div></div>' : '') +
                        '</div>';

                    if (!item.platform_configured) {
                        body += '<div class="cm-notice warn">Platform OAuth credentials for this provider have not been configured yet. Open <strong>Admin &rarr; Platform Setup</strong> to enable 1-click OAuth for this workspace.</div>';
                    }

                    if (item.scopes && item.scopes.length) {
                        body += '<div><div class="cm-section-label">OAuth Scopes</div><div class="cm-scope-chips">' +
                            item.scopes.map((s) => '<span class="cm-scope-chip">' + escapeHtml(s) + '</span>').join('') +
                            '</div></div>';
                    }

                    if (item.target && item.target.validation) {
                        const v = item.target.validation;
                        body += '<div class="cm-notice"><strong>Target (' + escapeHtml(item.target.name || item.fills) + '):</strong> ' +
                            escapeHtml((v.verdict || 'unknown').toUpperCase() + ' — ' + (v.message || '')) + '</div>';
                    }

                    if (item.docs_url) {
                        body += '<div><a class="cm-btn" href="' + escapeHtml(item.docs_url) + '" target="_blank" rel="noopener noreferrer">Provider Documentation</a></div>';
                    }
                } else {
                    body += '<div class="cm-kv-grid">' +
                        '<div class="cm-kv"><div class="cm-kv-k">Status</div><div class="cm-kv-v">' + escapeHtml(item.installed ? item.pluginStatus : 'Available') + '</div></div>' +
                        '<div class="cm-kv"><div class="cm-kv-k">Version</div><div class="cm-kv-v">' + escapeHtml(item.version || 'n/a') + '</div></div>' +
                        '<div class="cm-kv" style="grid-column:1 / -1;"><div class="cm-kv-k">Type</div><div class="cm-kv-v">' + escapeHtml(item.pluginType) + '</div></div>' +
                        '</div>' +
                        '<p class="cm-card-desc">' + escapeHtml(item.description) + '</p>';
                }

                let footer = '';
                if (item.custom) {
                    footer = this._ccDrawerFooter(item);
                } else if (item.kind === 'connector') {
                    if (item.connected) {
                        footer = '<button type="button" class="cm-btn" data-cm-check-status="' + escapeHtml(item.id) + '">Verify Status</button>' +
                            '<div style="display:flex;gap:8px;align-items:center;">' +
                            '<button type="button" class="cm-btn" data-cm-toggle="' + escapeHtml(item.id) + '">' + (item.enabled ? 'Pause' : 'Enable') + '</button>' +
                            '<button type="button" class="cm-btn danger" data-cm-disconnect="' + escapeHtml(item.id) + '">Disconnect</button>' +
                            '</div>';
                    } else if (item.platform_configured) {
                        footer = '<span class="cm-card-sub">1-click OAuth via relay</span>' +
                            '<button type="button" class="cm-btn primary" data-cm-connect="' + escapeHtml(item.id) + '">Connect Now</button>';
                    } else {
                        footer = '<span class="cm-card-sub">Operator setup required</span>' +
                            '<a class="cm-btn guided" href="/admin#platform-setup" target="_blank" rel="noopener noreferrer">Open Platform Setup</a>';
                    }
                } else {
                    footer = '<span class="cm-card-sub">Managed via /api/plugins</span>' +
                        '<a class="cm-btn primary" href="/admin#plugins" target="_blank" rel="noopener noreferrer">Open Plugins in Admin</a>';
                }

                return '<aside class="cm-drawer open" aria-label="Details and permissions">' +
                    '<div class="cm-drawer-header">' +
                    '<div style="display:flex;align-items:center;gap:10px;min-width:0;">' +
                    this._renderLogo(item, 'cm-card-logo') +
                    '<div style="min-width:0;"><div class="cm-card-name">' + escapeHtml(item.name) + '</div>' +
                    '<div class="cm-card-sub">' + escapeHtml(item.category) + '</div></div></div>' +
                    '<button type="button" class="cm-close-btn" data-cm-close-drawer="1" aria-label="Close details">&times;</button>' +
                    '</div>' +
                    '<div class="cm-drawer-body">' + body + '</div>' +
                    '<div class="cm-drawer-footer">' + footer + '</div>' +
                    '</aside>';
            },

            _handleModalClick(e) {
                if (this._ccClick(e)) return;
                if (e.target.closest('[data-cm-close-modal]')) {
                    this.closeExplorer();
                    return;
                }
                if (e.target.closest('[data-cm-close-drawer]')) {
                    this.drawerKey = null;
                    this.renderModal();
                    return;
                }
                if (e.target.closest('[data-cm-refresh]')) {
                    this.refresh();
                    return;
                }
                const catBtn = e.target.closest('[data-cm-cat]');
                if (catBtn) {
                    this.activeCategory = catBtn.getAttribute('data-cm-cat');
                    this.renderModal();
                    return;
                }
                const detBtn = e.target.closest('[data-cm-detail]');
                if (detBtn) {
                    this.drawerKey = detBtn.getAttribute('data-cm-detail');
                    this.renderModal();
                    return;
                }
                const togBtn = e.target.closest('[data-cm-toggle]');
                if (togBtn) {
                    const id = togBtn.getAttribute('data-cm-toggle');
                    const c = this.model.connectors.find((x) => x.id === id);
                    if (c) this.setConnectorEnabled(id, !c.enabled);
                    return;
                }
                const connBtn = e.target.closest('[data-cm-connect]');
                if (connBtn) {
                    this.connectOAuth(connBtn.getAttribute('data-cm-connect'));
                    return;
                }
                const discBtn = e.target.closest('[data-cm-disconnect]');
                if (discBtn) {
                    this.disconnectOAuth(discBtn.getAttribute('data-cm-disconnect'));
                    return;
                }
                const checkBtn = e.target.closest('[data-cm-check-status]');
                if (checkBtn) {
                    this.refreshSingleStatus(checkBtn.getAttribute('data-cm-check-status'));
                }
            },

            _toast(msg, isErr) {
                if (!doc) return;
                const old = doc.querySelector('.cm-toast');
                if (old && old.parentNode) old.parentNode.removeChild(old);
                const el = doc.createElement('div');
                el.className = 'cm-toast' + (isErr ? ' err' : '');
                el.setAttribute('role', 'status');
                el.textContent = String(msg || '');
                doc.body.appendChild(el);
                setTimeout(() => {
                    if (el.parentNode) el.parentNode.removeChild(el);
                }, 3000);
            }
        };

        return create.extend(ctrl, { win, doc, escapeHtml, safeExternalUrl });
    }

    const exported = {
        escapeHtml,
        safeExternalUrl,
        buildExplorerModel,
        filterExplorerItems,
        groupConnectorsTree,
        createConnectorsMenu
    };

    if (typeof module !== 'undefined' && module.exports) {
        module.exports = exported;
    }
    if (root) {
        root.ConnectorsMenuLib = exported;
        root.ConnectorsMenu = createConnectorsMenu({ window: root, document: root.document });
    }
})(typeof window !== 'undefined' ? window : null);
