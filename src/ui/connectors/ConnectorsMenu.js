/**
 * ConnectorsMenu — Chat input '+' popover & Plugin & Connector Explorer modal.
 *
 * Single source of truth: reads & mutates ONLY the existing backend vault &
 * plugin endpoints (/api/vault/connectors, /api/vault/connectors/<id>/enabled,
 * /api/vault/oauth/<id>/{connect,status,disconnect}, /api/plugins) shared with /admin#connectors and /admin#plugins.
 *
 * Zero duplicate client-side config stores, zero hardcoded credentials, zero
 * external CDN/font dependencies.
 */
(function (root) {
    'use strict';

    // Connectors the owner creates with their agent (card, key field, button) and the two
    // helpers for untrusted text: CreateConnector.js
    const create = root && root.CreateConnectorLib
        ? root.CreateConnectorLib
        : (typeof require === 'function' ? require('./CreateConnector.js') : null);
    // "Search 360 apps": FindApp.js
    const finder = root && root.FindAppLib
        ? root.FindAppLib
        : (typeof require === 'function' ? require('./FindApp.js') : null);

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
        netlify_connect: 'netlify',
        netlify: 'netlify',
        supabase: 'supabase'
    };
    const LOGINS = 'Logins and keys';

    const { escapeHtml, safeExternalUrl } = create;
    const LOAD_FAILED = 'The list could not be loaded just now.';
    const TEST_VIEW = 'Test view: clients do not see what cannot be connected yet';

    /** One line for a connection that is made outside this menu. Only a real check of the server makes it "Connected". */
    function liveStatus(live, now) {
        const min = Math.floor(((now || Date.now()) - Date.parse(live.checked_at || '')) / 60000);      // below 0: this device's clock is behind
        const ago = Number.isNaN(min) ? '' : min < 1 ? 'just now' : min < 60 ? min + ' min ago' : min < 2880 ? Math.round(min / 60) + ' h ago' : Math.round(min / 1440) + ' days ago';
        const by = live.managed_by ? ' · managed by ' + live.managed_by : '';
        if (live.state === 'connected' && ago) return 'Connected' + by + ' · checked ' + ago;
        if (live.state === 'checking') return 'Checking now' + by;
        return 'We could not check this just now' + (ago ? ' · last worked ' + ago : '') + by;
    }

    /** One line for a login or key the owner types in. Saved is not "connected": only a test of it says more. */
    function loginStatus(item) {
        if (!item.saved) return 'Not added yet' + (item.used ? '' : ' · nothing uses it yet');
        if (item.verdict === 'fail') return 'Saved · rejected by the provider';
        if (!item.complete) return 'Partly filled in';
        if (!item.used) return 'Saved · nothing uses it yet';
        if (item.pending) return 'Saved · not active yet';
        if (item.verdict === 'pass') return 'Saved · tested and working';
        return item.verdict ? 'Saved · not checked' : 'Saved';
    }

    /**
     * Pure helper: normalize connector & plugin payloads from /api/vault/connectors
     * and /api/plugins{,/available} into a unified explorer dataset without
     * mutating or duplicating any backend storage.
     */
    function buildExplorerModel(connectorsList, installedPlugins, availablePlugins, loginsList) {
        const connectors = (Array.isArray(connectorsList) ? connectorsList : []).map((c) => {
            const live = c.live && typeof c.live === 'object' ? { state: String(c.live.state || ''), checked_at: String(c.live.checked_at || ''), managed_by: String(c.live.managed_by || '') } : null;
            const connected = live ? live.state === 'connected' && Boolean(Date.parse(live.checked_at)) : Boolean(c.connected);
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
                custom: c.custom || null,
                live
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

        const logins = (Array.isArray(loginsList) ? loginsList : []).map((l) => ({
            kind: 'login',
            id: String(l.id || ''),
            name: String(l.name || l.id || ''),
            description: String(l.description || ''),
            category: LOGINS,
            icon: ICON_BY_ID[l.id] || '',
            type: String(l.type || 'api_key'),
            fields: l.type === 'api_key' ? [{ id: 'value', name: 'Your key', secret: true, required: true }]
                : (Array.isArray(l.fields) ? l.fields : []).map((f) => ({ id: String(f.id || ''), name: String(f.name || f.id || ''), secret: f.secret !== false, required: f.required !== false })),
            saved: l.saved === true,
            complete: l.complete === true,
            removable: l.removable === true,
            leaving: String(l.leaving || ''),
            used: l.used === true,
            verdict: String(l.verdict || ''),
            pending: String(l.pending || ''),
            docs_url: safeExternalUrl(l.docs_url || ''),
            connected: false,
            enabled: false,
            status: 'available'
        }));

        const categories = ['All', 'Connected'];
        const seen = new Set(categories);
        for (const c of connectors) {
            if (!seen.has(c.category)) {
                seen.add(c.category);
                categories.push(c.category);
            }
        }
        if (logins.length > 0) {
            categories.push(LOGINS);
        }
        if (plugins.length > 0 && !seen.has('Plugins')) {
            categories.push('Plugins');
        }

        return { connectors, logins, plugins, all: connectors.concat(logins, plugins), categories };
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
            canCreate: false,      // the owner can finish a connector of their own on this server
            testView: false,       // our own test accounts: rows that cannot be connected yet are listed too
            loaded: false,
            loading: false,
            authDenied: false,
            errorMessage: '',
            menuOpen: false,
            modalOpen: false,
            activeCategory: 'All',
            searchQuery: '',
            drawerKey: null, // "connector:<id>", "login:<id>" or "plugin:<id>"
            _loginNote: {},  // id -> what the last save answered: { text, bad, canForce }
            expandedGroups: {},
            _pendingOAuthId: null,
            _pollTimer: null,
            _busyIds: {},
            _changes: 0,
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
                    pop.setAttribute('role', 'dialog');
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
                    if (this.finderOpen) {
                        this.finderEscape();
                    } else if (this.drawerKey) {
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
                if (this.loading) {
                    if (!silent) this._changes++;         // asked for on purpose: the running answer may be too old
                    return this.model;
                }
                const seen = this._changes, again = (opts && opts.again) || 0;
                this.loading = true;
                this.errorMessage = '';
                try {
                    // what is installed belongs here; the catalogue of what could be installed is in the admin panel
                    const [cxRes, plRes] = await Promise.all([
                        this._api('/api/vault/connectors').catch(() => null),
                        this._api('/api/plugins').catch(() => null)
                    ]);

                    if (cxRes && (cxRes.status === 401 || cxRes.status === 403)) {
                        this.authDenied = true;
                        this.loaded = true;
                        this.model = buildExplorerModel([], [], []);
                    } else if (!cxRes || !cxRes.ok) {
                        this.authDenied = false;
                        this.errorMessage = LOAD_FAILED;
                        if (!silent) this._toast(this.errorMessage, true);
                    } else {
                        this.authDenied = false;
                        const cxData = await cxRes.json();
                        const plData = plRes && plRes.ok ? await plRes.json() : { plugins: [] };
                        this.relayOrigin = cxData.relay_origin || '';
                        this.canCreate = cxData.can_create === true;
                        this.testView = cxData.test_view === true;
                        this.removedConnectors = Array.isArray(cxData.removed) ? cxData.removed : [];
                        if (cxData.custom_error && cxData.custom_error !== this._toldError) this._toast(cxData.custom_error, true);
                        this._toldError = cxData.custom_error || '';
                        this.model = buildExplorerModel(cxData.connectors || [], plData.plugins || [], [], cxData.logins);
                        this.loaded = true;
                        this._waitForChecks(cxData.live_checking === true);
                    }
                } catch (err) {
                    this.errorMessage = LOAD_FAILED;
                    if (!silent) this._toast(this.errorMessage, true);
                } finally {
                    this.loading = false;
                    this.renderAll();
                }
                if (seen !== this._changes && again < 3) return this.refresh({ silent, again: again + 1 });
                return this.model;
            },

            /** A check of a live connection takes some seconds and runs on the server: look again while somebody is looking. */
            _waitForChecks(checking) {
                clearTimeout(this._checkTimer);
                if (!checking) this._checkLooks = 0;
                else if ((this.menuOpen || this.modalOpen) && (this._checkLooks = (this._checkLooks || 0) + 1) <= 8) {
                    this._checkTimer = setTimeout(() => { if (this.menuOpen || this.modalOpen) this.refresh({ silent: true }); }, 4000);
                }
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
                    this._changes++;         // a list that is on its way was read before this
                    const target = this.model.connectors.find((c) => c.id === credId);
                    if (target) target.enabled = Boolean(d.enabled);
                    if (target && target.custom && !d.enabled) target.custom.allow_write = false;    // the server took it back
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

            /** Takes a saved login or key back: the server says whether everything that had it no longer does. */
            async removeLogin(id) {
                const busyKey = 'login:' + id;
                if (this._busyIds[busyKey]) return false;
                const say = (text, bad) => {
                    this._loginNote[id] = { text, bad: Boolean(bad), canForce: false };
                    this.renderModal();
                };
                this._busyIds[busyKey] = true;
                say('Removing...');
                let d = {};
                try {
                    const r = await this._api('/api/vault/credentials/' + encodeURIComponent(id), { method: 'DELETE' });
                    d = await r.json().catch(() => ({}));
                } catch (_) {
                    d = { message: 'Not removed. The server could not be reached.' };
                }
                delete this._busyIds[busyKey];
                this._removeAsk = null;
                const removed = d.ok === true && d.removed === true;
                if (d.ok) {
                    Array.from(doc && doc.querySelectorAll ? doc.querySelectorAll('[data-cm-field]') : []).forEach((el) => { el.value = ''; });
                }
                say(d.message || d.error || 'Not removed. Please try again.', !removed);
                this._changes++;         // a list that is on its way was read before this
                await this.refresh();
                return removed;
            },

            /** What was typed goes to the vault route that /admin uses too, and nowhere else. */
            async saveLogin(form, force) {
                const id = form.getAttribute('data-cm-login');
                const item = this.model.logins.find((l) => l.id === id);
                const busyKey = 'login:' + id;
                if (!item || this._busyIds[busyKey]) return false;
                const typed = {};
                const inputs = Array.from(form.querySelectorAll('[data-cm-field]'));
                inputs.forEach((el) => {
                    const v = String(el.value || '').trim();
                    if (v) typed[el.getAttribute('data-cm-field')] = v;
                });
                const say = (text, bad, canForce) => {
                    this._loginNote[id] = { text, bad: Boolean(bad), canForce: Boolean(canForce) };
                    this.renderModal();
                };
                if (!Object.keys(typed).length || (!item.complete && item.fields.some((f) => f.required && !typed[f.id]))) {
                    say(item.complete ? 'Type what you want to change.' : 'Fill in every field.', true);
                    return false;
                }
                const body = item.type === 'api_key' ? { value: typed.value } : { fields: typed };
                if (force) body.force = true;
                this._busyIds[busyKey] = true;
                say('Saving...');
                try {
                    const r = await this._api('/api/vault/credentials/' + encodeURIComponent(id), {
                        method: 'PUT',
                        headers: { 'Content-Type': 'application/json' },
                        body: JSON.stringify(body)
                    });
                    const d = await r.json().catch(() => ({}));
                    if (!r.ok || !d.ok) {
                        delete this._busyIds[busyKey];
                        say('Not saved. ' + (d.message || d.error || 'Please try again.'), true, d.can_force === true);
                        return false;
                    }
                    // the fields as they are drawn now: they must not come back filled
                    Array.from(doc && doc.querySelectorAll ? doc.querySelectorAll('[data-cm-field]') : []).concat(inputs).forEach((el) => { el.value = ''; });
                    delete this._busyIds[busyKey];
                    say(d.active === false ? d.message
                        : d.verdict === 'pass' ? 'Saved and working.'
                        : d.verdict === 'fail' ? 'Saved, but the provider rejected it.'
                        : d.verdict ? 'Saved. It could not be checked just now.'
                        : (d.restarting || []).length ? 'Saved. Your agent restarts in a few seconds to pick it up.' : 'Saved.',
                        d.verdict === 'fail');
                    await this.refresh();
                    return true;
                } catch (_) {
                    delete this._busyIds[busyKey];
                    say('Not saved. The server could not be reached.', true);
                    return false;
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
                        throw new Error(d.error || 'This app cannot be connected yet.');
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
                    this._toast(err.message || 'Could not start the sign-in', true);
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

            openMenu() {
                this.menuOpen = true;
                this._checkLooks = 0;
                if (!this.loading) this.refresh({ silent: true });     // every time: a key can have arrived since
                this.renderMenu();
                this._positionPopover();
            },

            closeMenu() {
                this.menuOpen = false;
                this.renderMenu();
            },

            openExplorer(category, drawerKey) {
                this.closeMenu();
                this.modalOpen = true;
                this._checkLooks = 0;
                if (category) this.activeCategory = category;
                this._loginNote = {};
                this._removeAsk = null;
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
                // above the button; with next to no room there (keyboard open, panel dragged up) it covers the button
                const least = Math.min(300, win.innerHeight - 24);
                const bottomOffset = Math.min(Math.max(12, win.innerHeight - rect.top + 8), win.innerHeight - 12 - least);
                pop.style.bottom = bottomOffset + 'px';
                // one box, 326 wide as in ConnectorsMenu.css, never taller than the room above the button
                pop.style.setProperty('--cm-room', (win.innerHeight - bottomOffset - 12) + 'px');
                const estWidth = Math.min(326, win.innerWidth - 20);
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
                const active = this.model.connectors.filter((c) => c.connected && c.enabled && !c.live);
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
                const oldList = pop.querySelector && pop.querySelector('.cm-tree-scroll');
                const scrolled = oldList ? oldList.scrollTop : 0;

                const connected = this.model.connectors.filter((c) => c.connected);
                const enabled = connected.filter((c) => c.enabled);
                const isTextMode = Boolean(win && win.TranscriptPanel && win.TranscriptPanel.textMode);

                const usable = this.loaded && !this.authDenied;
                const subText = !usable ? '' : this.testView ? TEST_VIEW
                    : (enabled.length + ' active · ' + connected.length + ' connected');
                const body = this.authDenied ? '<div class="cm-notice">Sign in as the owner of this account to connect apps.</div>'
                    : !this.loaded ? '<div class="cm-notice">' + (this.errorMessage ? escapeHtml(this.errorMessage) : 'Loading...') + '</div>'
                    : this._renderTreeBody(connected);

                const icon = (paths) => '<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true">' + paths + '</svg>';
                const quick = (action, label, title, paths, extra) => '<button type="button" class="cm-quick-btn" data-cm-action="' + action + '" title="' + title + '"' + (extra || '') + '>' + icon(paths) + '<span>' + label + '</span></button>';

                // Connectors are what this box is for, and the part is always there: it says what can be connected, or
                // that nothing can. The quick actions are one slim row under it.
                pop.innerHTML =
                    '<div class="cm-tree-panel">' +
                    '<div class="cm-tree-header">' +
                    '<div><div class="cm-tree-title">Connectors</div>' +
                    '<div class="cm-tree-sub">' + escapeHtml(subText) + '</div></div>' +
                    (!usable || !(this.model.all.length || this.canCreate || this.testView) ? '' :
                    '<button type="button" class="cm-all-btn" data-cm-open-explorer="All">See all' +
                    '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" aria-hidden="true"><polyline points="9 18 15 12 9 6"/></svg></button>') +
                    '</div>' +
                    '<div class="cm-tree-scroll">' + body + '</div>' +
                    (!usable || !(this.canCreate || this.testView) ? '' : '<div class="cm-tree-footer">' +
                    '<button type="button" class="cm-cta-btn cc-create-row" data-cm-action="create-connector">' +
                    icon('<path d="M12 5v14"/><path d="M5 12h14"/>') + '<span>Create a connector</span></button></div>') +
                    '<div class="cm-quick-row" role="group" aria-label="Quick actions">' +
                    quick('upload', 'Attach', 'Attach a file or photo', '<path d="M21.44 11.05l-9.19 9.19a6 6 0 0 1-8.49-8.49l9.19-9.19a4 4 0 0 1 5.66 5.66l-9.2 9.19a2 2 0 0 1-2.83-2.83l8.49-8.48"/>') +
                    quick('toggle-mode', 'Text only', 'Mute voice replies', '<rect x="2" y="4" width="20" height="16" rx="2"/><line x1="6" y1="8" x2="6.01" y2="8"/><line x1="10" y1="8" x2="10.01" y2="8"/><line x1="14" y1="8" x2="14.01" y2="8"/><line x1="7" y1="16" x2="17" y2="16"/>',
                        ' role="switch" aria-checked="' + String(isTextMode) + '"') +
                    quick('toggle-canvas', 'Canvas', 'Show or hide the canvas', '<rect x="3" y="3" width="18" height="18" rx="2"/><line x1="9" y1="3" x2="9" y2="21"/>') +
                    '</div></div>';
                const newList = scrolled && pop.querySelector('.cm-tree-scroll');
                if (newList) newList.scrollTop = scrolled;   // a switch or a group must not jump the list to the top

                pop.onclick = (e) => this._handlePopoverClick(e);
            },

            _renderTreeBody(connected) {
                // what is connected stands at the top with its switch, so it is not listed a second time below
                // installed plugins are listed only beside connectors: by themselves there is nothing to connect in them
                const plugins = this.canCreate || this.testView || this.model.connectors.length > 0;
                const logins = this.model.logins;
                const groups = groupConnectorsTree(this.model)
                    .filter((g) => plugins || g.name !== 'Plugins')
                    .map((g) => Object.assign({}, g, { items: g.items.filter((i) => !(i.kind === 'connector' && (i.connected || i.live))) }))
                    .filter((g) => g.items.length);
                const unproven = this.model.connectors.filter((c) => c.live && !c.connected);    // no "Connected" over these
                const find = this.findFieldHtml();
                const adding = '<div class="cm-section-label">' + (connected.length ? 'Add more' : 'Add a connector') + '</div>' + find;
                if (!groups.length && !connected.length && !unproven.length && !logins.length) {
                    return '<div class="cm-notice">' + (find ? 'Nothing connected yet.' : 'Nothing can be connected here yet.') + '</div>' + (find ? adding : '');
                }

                let html = '';
                if (connected.length > 0) {
                    html += '<div class="cm-section-label">Connected</div>';
                    html += connected.map((c) => this._renderTreeLeaf(c)).join('');
                }
                if (unproven.length > 0) {
                    html += '<div class="cm-section-label">Set up for you</div>';
                    html += unproven.map((c) => this._renderTreeLeaf(c)).join('');
                }
                if (logins.length > 0) {
                    html += '<div class="cm-section-label">' + LOGINS + '</div>';
                    html += logins.map((l) => this._renderTreeLeaf(l)).join('');
                }
                if (html) {
                    if (!groups.length && !find) return html;
                    html += '<div class="cm-divider"></div>';
                }

                html += adding;
                html += groups.map((g) => {
                    const expanded = this.expandedGroups[g.name] !== undefined
                        ? Boolean(this.expandedGroups[g.name])
                        : (!connected.length && g.name === groups[0].name);
                    return '<div class="cm-tree-group' + (expanded ? ' expanded' : '') + '">' +
                        '<button type="button" class="cm-tree-group-btn" aria-expanded="' + String(expanded) + '" data-cm-group="' + escapeHtml(g.name) + '">' +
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
                if (item.kind === 'login') {
                    actionHtml = '<button type="button" class="cm-mini-btn" data-cm-detail="' + escapeHtml(key) + '" aria-label="' +
                        (item.saved ? 'Change ' : 'Add ') + escapeHtml(item.name) + '">' + (item.saved ? 'Change' : '+ Add') + '</button>';
                } else if (item.live) {
                    actionHtml = '<button type="button" class="cm-mini-btn guided" data-cm-detail="' + escapeHtml(key) + '">Details</button>';
                } else if (item.kind === 'connector') {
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
                        actionHtml = '<button type="button" class="cm-mini-btn guided" data-cm-detail="' + escapeHtml(key) + '">Details</button>';
                    }
                } else {
                    actionHtml = '<button type="button" class="cm-mini-btn" data-cm-detail="' + escapeHtml(key) + '">' + (item.installed ? 'Installed' : 'Details') + '</button>';
                }

                const meta = item.kind === 'login' ? loginStatus(item) : item.live ? liveStatus(item.live) : item.kind === 'connector'
                    ? (item.custom && !item.connected) ? create.rowStatus(item) : (item.connected ? (item.enabled ? ('Active · ' + (item.account || 'Connected')) : 'Connected · paused') : (item.platform_configured ? 'Sign in to connect' : 'Not ready yet'))
                    : (item.installed ? ('Plugin · ' + item.pluginStatus) : 'Catalog plugin');

                return '<div class="cm-leaf">' +
                    '<div class="cm-leaf-main">' +
                    this._renderLogo(item, 'cm-mini-logo') +
                    '<div style="min-width:0;">' +
                    '<div class="cm-leaf-name">' + escapeHtml(item.name) + '</div>' +
                    '<div class="cm-leaf-meta">' + escapeHtml(meta) + '</div>' +
                    (item.leaving ? '<div class="cm-leaf-meta" style="white-space:normal;">' + escapeHtml(item.leaving) + '</div>' : '') +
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
                    } else if (act === 'create-connector') {
                        this.startCreate();
                    }
                    return;
                }

                if (e.target.closest('[data-cm-find]')) {
                    this.openFinder();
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
                    this.expandedGroups[g] = grpBtn.getAttribute('aria-expanded') !== 'true';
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
                if (!this.modalOpen) {
                    rootEl.innerHTML = '';      // a key that was typed and not sent goes with it
                    return;
                }

                const typed = this._typedLogin(rootEl);      // the window is redrawn as a whole
                const items = filterExplorerItems(this.model, this.activeCategory, this.searchQuery);
                const sidebarHtml = this.model.categories.map((cat) => {
                    const count = filterExplorerItems(this.model, cat, '').length;
                    return '<button type="button" class="cm-cat-btn' + (this.activeCategory === cat ? ' active' : '') + '" data-cm-cat="' + escapeHtml(cat) + '">' +
                        '<span>' + escapeHtml(cat) + '</span>' +
                        '<span class="cm-cat-count">' + count + '</span></button>';
                }).join('');

                let gridHtml = '';
                if (this.authDenied) {
                    gridHtml = '<div class="cm-notice warn">Sign in as the owner to manage connectors and plugins.</div>';
                } else if (!this.loaded) {
                    gridHtml = '<div class="cm-notice">' + (this.errorMessage ? escapeHtml(this.errorMessage) + ' Press Refresh to try again.' : 'Loading...') + '</div>';
                } else if (!items.length && !this.model.all.length) {
                    gridHtml = '<div class="cm-notice">Nothing can be connected here yet.</div>';
                } else if (!items.length) {
                    gridHtml = '<div class="cm-notice">No connectors or plugins match your current filter.</div>';
                } else {
                    gridHtml = (this.errorMessage ? '<div class="cm-notice warn">' + escapeHtml(this.errorMessage) + ' This is the last list.</div>' : '') +
                        '<div class="cm-grid">' + items.map((it) => this._renderExplorerCard(it)).join('') + '</div>';
                }
                gridHtml += this._ccRemovedHtml();

                const drawerHtml = this._renderDetailDrawer();

                rootEl.innerHTML =
                    '<div class="cm-modal">' +
                    '<div class="cm-modal-header">' +
                    '<div><div class="cm-modal-title-row">' +
                    '<h2 id="cm-modal-title">Connectors and plugins</h2>' +
                    '</div><p class="cm-modal-sub">' + (this.testView ? TEST_VIEW : 'What your agent can work with') + '</p></div>' +
                    '<div class="cm-modal-controls">' +
                    (this.authDenied || !(this.canCreate || this.testView) ? '' : '<button type="button" class="cm-btn cc-btn" data-cm-find="1">Find an app</button>' +
                        '<button type="button" class="cm-btn primary cc-btn" data-cc-create="1">Create a connector</button>') +
                    '<input type="search" class="cm-search-input" id="cm-modal-search" placeholder="Search connectors or plugins..." value="' + escapeHtml(this.searchQuery) + '">' +
                    '<a class="cm-btn" href="/admin#connectors" target="_blank" rel="noopener noreferrer">Admin Panel</a>' +
                    '<button type="button" class="cm-btn" data-cm-refresh="1">Refresh</button>' +
                    '<button type="button" class="cm-close-btn" data-cm-close-modal="1" aria-label="Close">&times;</button>' +
                    '</div></div>' +
                    '<div class="cm-modal-body">' +
                    '<nav class="cm-sidebar" aria-label="Categories">' + sidebarHtml + '</nav>' +
                    '<div class="cm-grid-wrap">' + gridHtml + '</div>' +
                    drawerHtml +
                    '</div></div>';

                this._wireLoginForm(rootEl, typed);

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

            _typedLogin(rootEl) {
                const form = rootEl.querySelector ? rootEl.querySelector('[data-cm-login]') : null;
                if (!form) return null;
                const typed = { id: form.getAttribute('data-cm-login'), values: {}, focused: '' };
                form.querySelectorAll('[data-cm-field]').forEach((el) => {
                    typed.values[el.getAttribute('data-cm-field')] = el.value;
                    if (doc.activeElement === el) typed.focused = el.getAttribute('data-cm-field');
                });
                return typed;
            },

            _wireLoginForm(rootEl, typed) {
                const form = rootEl.querySelector ? rootEl.querySelector('[data-cm-login]') : null;
                if (!form) return;
                form.onsubmit = (e) => {
                    e.preventDefault();
                    this.saveLogin(form, false);
                };
                const force = form.querySelector('[data-cm-force]');
                if (force) force.onclick = () => this.saveLogin(form, true);
                const id = form.getAttribute('data-cm-login');
                const ask = (which) => { this._removeAsk = which; delete this._loginNote[id]; this.renderModal(); };
                const remove = form.querySelector('[data-cm-remove]');
                if (remove) remove.onclick = () => ask(id);
                const keep = form.querySelector('[data-cm-keep]');
                if (keep) keep.onclick = () => ask(null);
                const yes = form.querySelector('[data-cm-remove-yes]');
                if (yes) yes.onclick = () => this.removeLogin(id);
                if (!typed || typed.id !== form.getAttribute('data-cm-login')) return;
                form.querySelectorAll('[data-cm-field]').forEach((el) => {
                    const name = el.getAttribute('data-cm-field');
                    el.value = typed.values[name] || '';
                    if (name === typed.focused) el.focus({ preventScroll: true });
                });
            },

            _loginBody(item) {
                const busy = Boolean(this._busyIds['login:' + item.id]) ? ' disabled' : '';
                const note = this._loginNote[item.id];
                // No name attributes and method post: a form sent by accident carries nothing.
                return '<div class="cm-kv-grid"><div class="cm-kv" style="grid-column:1 / -1;"><div class="cm-kv-k">Status</div>' +
                    '<div class="cm-kv-v" style="white-space:normal;">' + escapeHtml(loginStatus(item)) + '</div></div></div>' +
                    (item.description ? '<p class="cm-card-desc">' + escapeHtml(item.description) + '</p>' : '') +
                    (item.used ? '' : '<div class="cm-notice warn">This is only stored. Your agent cannot use it yet.</div>') +
                    (item.pending && item.used ? '<div class="cm-notice warn">' + escapeHtml(item.pending) + '</div>' : '') +
                    (item.leaving && !note ? '<div class="cm-notice warn" role="status">' + escapeHtml(item.leaving) + '</div>' : '') +
                    '<form class="cc-form" method="post" data-cm-login="' + escapeHtml(item.id) + '">' +
                    item.fields.map((f) => '<label class="cc-field"><span>' + escapeHtml(f.name) + '</span><input type="' + (f.secret ? 'password' : 'text') +
                        '" data-cm-field="' + escapeHtml(f.id) + '" autocomplete="' + (f.secret ? 'new-password' : 'off') +
                        '" autocapitalize="off" spellcheck="false" maxlength="8192"' + busy + '></label>').join('') +
                    (note ? '<div class="cm-notice' + (note.bad ? ' warn' : '') + '" role="status">' + escapeHtml(note.text) + '</div>' : '') +
                    '<button type="submit" class="cm-btn primary cc-btn cc-wide"' + busy + '>' + (item.saved ? 'Save changes' : 'Save') + '</button>' +
                    (note && note.canForce ? '<button type="button" class="cm-btn cc-btn cc-wide" data-cm-force="1"' + busy + '>Save anyway</button>' : '') +
                    (!item.removable ? '' : this._removeAsk !== item.id
                        ? '<button type="button" class="cm-btn cc-btn cc-wide" data-cm-remove="1"' + busy + '>Remove</button>'
                        : '<div class="cm-notice warn" role="alert">Remove the ' + escapeHtml(item.name) + ' login? Your agent can no longer use it.</div>' +
                            '<button type="button" class="cm-btn danger cc-btn cc-wide" data-cm-remove-yes="1"' + busy + '>Yes, remove</button>' +
                            '<button type="button" class="cm-btn cc-btn cc-wide" data-cm-keep="1"' + busy + '>Keep it</button>') +
                    '<p class="cc-small">Saved values are not shown again. Never type them into the chat.</p></form>' +
                    (item.docs_url ? '<div><a class="cm-btn cc-btn" href="' + escapeHtml(item.docs_url) + '" target="_blank" rel="noopener noreferrer">Open ' +
                        escapeHtml(item.name) + '</a></div>' : '');
            },

            _renderExplorerCard(item) {
                const key = item.kind + ':' + item.id;
                if (item.kind === 'login') {
                    return '<article class="cm-card"><div><div class="cm-card-top"><div class="cm-card-id">' +
                        this._renderLogo(item, 'cm-card-logo') +
                        '<div style="min-width:0;"><div class="cm-card-name">' + escapeHtml(item.name) + '</div>' +
                        '<div class="cm-card-sub">' + escapeHtml(item.category) + '</div></div></div>' +
                        '<span class="cm-status-pill ' + (item.verdict === 'fail' ? 'guided' : 'available') + '">' + (item.saved ? 'Saved' : 'Not added') + '</span></div>' +
                        '<p class="cm-card-desc" style="margin-top:9px;">' + escapeHtml(item.description) + '</p>' +
                        '<div class="cm-card-sub" style="margin-top:8px;">' + escapeHtml(loginStatus(item)) + '</div>' +
                        (item.leaving ? '<div class="cm-card-sub" style="margin-top:4px;white-space:normal;">' + escapeHtml(item.leaving) + '</div>' : '') + '</div>' +
                        '<div class="cm-card-footer"><button type="button" class="cm-btn primary" data-cm-detail="' + escapeHtml(key) + '">' +
                        (item.saved ? 'Change' : 'Add') + '</button></div></article>';
                }
                const statusLabel = item.live ? (item.connected ? 'Connected' : item.live.state === 'checking' ? 'Checking' : 'Not checked') : item.kind === 'plugin'
                    ? (item.installed ? 'Installed' : 'Catalog')
                    : (item.custom && create.rowStatus(item)) ? create.rowStatus(item) : (item.connected ? (item.enabled ? 'Connected' : 'Paused') : (item.platform_configured ? 'Available' : 'Not ready yet'));
                const pillCls = item.connected ? 'connected' : (item.status === 'guided' ? 'guided' : 'available');

                let footerLeft = '';
                if (item.live) {
                    footerLeft = '';
                } else if (item.kind === 'connector') {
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
                        footerLeft = '';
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
                    (item.live || (item.kind === 'connector' && item.connected)
                        ? '<div class="cm-card-account" style="margin-top:8px;">' + escapeHtml(item.live ? liveStatus(item.live) : item.account || 'Connected') + '</div>'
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
                const list = kind === 'plugin' ? this.model.plugins : kind === 'login' ? this.model.logins : this.model.connectors;
                return list.find((x) => x.id === id) || null;
            },

            _renderDetailDrawer() {
                const item = this._findByKey(this.drawerKey);
                if (!item || item.id !== this._removeAsk) this._removeAsk = null;      // a question does not outlive its form
                if (!item) return '<aside class="cm-drawer" aria-hidden="true"></aside>';

                let body = '';

                if (item.kind === 'login') {
                    body = this._loginBody(item);
                } else if (item.custom) {
                    body = this._ccDrawerBody(item);
                } else if (item.live) {
                    body = '<div class="cm-kv-grid"><div class="cm-kv" style="grid-column:1 / -1;"><div class="cm-kv-k">Status</div><div class="cm-kv-v">' +
                        escapeHtml(liveStatus(item.live)) + '</div></div></div>' +
                        '<p class="cm-card-desc">' + escapeHtml(item.description) + '</p>' +
                        '<div class="cm-notice">' + (item.live.managed_by
                        ? 'JamBot looks after this connection for you.' : 'This connection was set up for you.') +
                        ' There is nothing to sign in to here. To change it, ask your agent.</div>';
                } else if (item.kind === 'connector') {
                    body += '<div class="cm-kv-grid">' +
                        '<div class="cm-kv"><div class="cm-kv-k">Status</div><div class="cm-kv-v">' +
                        (item.connected ? (item.enabled ? 'Connected · Active' : 'Connected · Paused') : (item.platform_configured ? 'Not Connected' : 'Not ready yet')) +
                        '</div></div>' +
                        '<div class="cm-kv"><div class="cm-kv-k">Category</div><div class="cm-kv-v">' + escapeHtml(item.category) + '</div></div>' +
                        '<div class="cm-kv" style="grid-column:1 / -1;"><div class="cm-kv-k">Connected Account</div><div class="cm-kv-v">' +
                        escapeHtml(item.account || 'Not linked') + '</div></div>' +
                        (item.connected_at ? '<div class="cm-kv" style="grid-column:1 / -1;"><div class="cm-kv-k">Connected At</div><div class="cm-kv-v">' + escapeHtml(item.connected_at) + '</div></div>' : '') +
                        '</div>';

                    if (!item.platform_configured) {
                        body += '<div class="cm-notice warn">This app cannot be connected yet.</div>';
                    }

                    if (item.scopes && item.scopes.length) {
                        body += '<div><div class="cm-section-label">What it may do</div><div class="cm-scope-chips">' +
                            item.scopes.map((s) => '<span class="cm-scope-chip">' + escapeHtml(s) + '</span>').join('') +
                            '</div></div>';
                    }

                    if (item.target && item.target.not_active) {
                        body += '<div class="cm-notice warn">' + escapeHtml(item.target.not_active) + '</div>';
                    }

                    if (item.target && item.target.validation && !(item.target.not_active && item.target.validation.verdict === 'pass')) {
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
                if (item.kind === 'login') {
                    footer = '<span class="cm-card-sub">Also under Connections</span>' +
                        '<a class="cm-btn" href="/admin#connections" target="_blank" rel="noopener noreferrer">Open Connections</a>';
                } else if (item.custom) {
                    footer = this._ccDrawerFooter(item);
                } else if (item.live) {
                    footer = '<span class="cm-card-sub">Checked when you open this menu, at most every 10 minutes</span>';
                } else if (item.kind === 'connector') {
                    if (item.connected) {
                        footer = '<button type="button" class="cm-btn" data-cm-check-status="' + escapeHtml(item.id) + '">Verify Status</button>' +
                            '<div style="display:flex;gap:8px;align-items:center;">' +
                            '<button type="button" class="cm-btn" data-cm-toggle="' + escapeHtml(item.id) + '">' + (item.enabled ? 'Pause' : 'Enable') + '</button>' +
                            '<button type="button" class="cm-btn danger" data-cm-disconnect="' + escapeHtml(item.id) + '">Disconnect</button>' +
                            '</div>';
                    } else if (item.platform_configured) {
                        footer = '<span class="cm-card-sub">You sign in on their page</span>' +
                            '<button type="button" class="cm-btn primary" data-cm-connect="' + escapeHtml(item.id) + '">Connect Now</button>';
                    } else {
                        footer = '<span class="cm-card-sub">Not ready yet</span>';
                    }
                } else {
                    footer = '<span class="cm-card-sub">Managed in the admin panel</span>' +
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
                if (e.target.closest('[data-cm-find]')) {
                    this.closeExplorer();
                    this.openFinder();
                    return;
                }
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
                this._liftToast();
                setTimeout(() => {
                    if (el.parentNode) el.parentNode.removeChild(el);
                }, 3000);
            },

            /** The agent's notice lies at the bottom too (18px up): a message sits above it, never on it. */
            _liftToast() {
                const toast = doc && doc.querySelector('.cm-toast');
                const bar = doc && doc.getElementById('cc-notice');
                if (toast) toast.style.bottom = bar && bar.offsetHeight ? (bar.offsetHeight + 26) + 'px' : '';
            }
        };

        return finder.extend(create.extend(ctrl, { win, doc }), { win, doc });
    }

    const exported = {
        escapeHtml,
        safeExternalUrl,
        buildExplorerModel,
        filterExplorerItems,
        groupConnectorsTree,
        liveStatus,
        loginStatus,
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
