/**
 * FindApp: "Search 360 apps", on top of ConnectorsMenu.
 *
 * The list (config/app-directory.json) comes from GET /api/vault/apps and only when the search is first
 * opened. Each app has one state, and the list never says "connected": for an app that is already in the
 * connectors list it only offers to open that row, where the real check speaks.
 * Every text from the list goes through escapeHtml. Nothing is kept in the browser.
 */
(function (root) {
    'use strict';

    const create = root && root.CreateConnectorLib ? root.CreateConnectorLib : require('./CreateConnector.js');
    const { escapeHtml: esc, safeExternalUrl } = create;

    const API = '/api/vault/apps';
    const ROWS = 8;
    const PROMPT = 'Search 360 apps';
    const LOAD_FAILED = 'The list could not be loaded just now.';

    // state -> [short word on a row, heading, what it means]
    const STATES = {
        ready: ['Ready', 'Ready to connect', 'You copy one key from the app and type it in yourself. It is tested right away; if the test cannot tell, it says so.'],
        try: ['Try with a key', 'You can try it with a key', 'Your agent sets it up with you. Nobody here has tried it with a real account.'],
        signin: ['Sign-in coming', 'Sign-in is being set up', 'This app is connected by signing in on its own page. That is not ready here yet.'],
        shared: ['Nothing to connect', 'Nothing to connect', 'This is set up once for the whole service, not here. Ask your agent whether it is ready.'],
        no: ['Not possible yet', 'Not possible yet', 'The app gives no public way in that we can use.'],
        unchecked: ['Not checked', 'Not checked yet', 'We have not looked into this one. Your agent can.'],
        mine: ['In your list', 'In your connectors', 'This is already in your list. Open it to see how it stands.']
    };
    const ORDER = ['ready', 'try', 'signin', 'unchecked', 'no', 'shared'];
    // Words that say nothing about which app is meant.
    const FILLER = new Set(('your agent can see the and you what are to or of is in it their them make find look up there a an my for with app apps connect').split(' '));

    function norm(s) {
        return String(s == null ? '' : s).normalize('NFD').replace(/[\u0300-\u036f]/g, '').toLowerCase().replace(/[^a-z0-9]+/g, ' ').trim();
    }

    /** Letters added, left out, changed or swapped, stopping above `max`. */
    function distance(a, b, max) {
        if (Math.abs(a.length - b.length) > max) return max + 1;
        let two = null, one = Array.from({ length: b.length + 1 }, (_, j) => j);
        for (let i = 1; i <= a.length; i++) {
            const row = [i];
            let low = i;
            for (let j = 1; j <= b.length; j++) {
                let d = Math.min(one[j] + 1, row[j - 1] + 1, one[j - 1] + (a[i - 1] === b[j - 1] ? 0 : 1));
                if (i > 1 && j > 1 && a[i - 1] === b[j - 2] && a[i - 2] === b[j - 1]) d = Math.min(d, two[j - 2] + 1);
                row[j] = d;
                if (d < low) low = d;
            }
            if (low > max) return max + 1;
            two = one;
            one = row;
        }
        return one[b.length];
    }

    const slack = (word) => (word.length >= 8 ? 2 : word.length >= 4 ? 1 : 0);
    // The whole word, or its beginning while it is still being typed.
    const near = (typed, word) => {
        const max = slack(typed);
        return max > 0 && (distance(typed, word, max) <= max || (word.length > typed.length && distance(typed, word.slice(0, typed.length), max) <= max));
    };

    function indexOf(directory) {
        const often = directory.often || [];
        return (directory.apps || []).map((app) => {
            const name = norm(app.name);
            return {
                app,
                whole: name.replace(/ /g, ''),
                names: (name + ' ' + norm(app.also)).split(' ').filter(Boolean),
                about: (norm((directory.words || {})[app.cat]) + ' ' + norm(app.cat) + ' ' + norm(app.does)).split(' ').filter((w) => w && !FILLER.has(w)),
                often: often.indexOf(app.id)
            };
        });
    }

    function score(entry, whole, tokens) {
        const { names, about } = entry;
        if (entry.whole === whole) return 1000;
        if (entry.whole.startsWith(whole)) return 900;
        if (tokens.every((t) => names.some((w) => w.startsWith(t)))) return 800;
        if (whole.length >= 4 && entry.whole.indexOf(whole) !== -1) return 600;
        if (whole.length >= 2 && tokens.every((t) => names.concat(about).some((w) => (t.length > 1 ? w.startsWith(t) : w === t)))) return 400;
        if (near(whole, entry.whole) || tokens.every((t) => names.some((w) => near(t, w)))) return 300;
        if (tokens.every((t) => names.concat(about).some((w) => w.startsWith(t) || near(t, w)))) return 100;
        return 0;
    }

    /** The apps that fit what was typed, best first. */
    function search(index, query) {
        let tokens = norm(query).split(' ').filter(Boolean);
        const whole = tokens.join('');
        if (!whole) return [];
        const meant = tokens.filter((t) => !FILLER.has(t));
        if (meant.length) tokens = meant;
        const rank = (e) => (e.often < 0 ? 100 : e.often);
        return index.map((e) => [score(e, whole, tokens), e]).filter((p) => p[0] > 0)
            .sort((a, b) => b[0] - a[0] || rank(a[1]) - rank(b[1]) || ORDER.indexOf(a[1].app.state) - ORDER.indexOf(b[1].app.state) ||
                a[1].app.name.localeCompare(b[1].app.name))
            .map((p) => p[1].app);
    }

    /** The row of the connectors list, or of the logins the owner types in, that is this app, if there is one. */
    function rowFor(app, connectors, logins) {
        const list = connectors || [];
        const builtin = list.find((c) => !c.custom && (app.rows || []).indexOf(c.id) !== -1 && (c.connected || c.live || c.platform_configured));
        if (builtin) return builtin;
        return list.find((c) => {
            const host = c.custom && c.custom.card && c.custom.card.host;
            if (!host) return false;
            if (app.connect) return host === app.connect.host;
            return norm(c.name) === norm(app.name) && (app.sites || []).some((s) => host === s || host.endsWith('.' + s));
        }) || (app.state === 'ready' ? null       // that way tests the key and gives the agent its tools
            : (logins || []).find((l) => l.id === app.id || norm(l.name) === norm(app.name))) || null;
    }

    const linkHost = (url) => {
        try { return new URL(url).hostname; } catch (_) { return ''; }
    };

    function rowHtml(app, state) {
        return '<li><button type="button" class="cm-find-row" data-cf-app="' + esc(app.id) + '">' +
            '<span class="cm-mini-logo" aria-hidden="true">' + esc(String(app.name || '?').charAt(0).toUpperCase()) + '</span>' +
            '<span class="cm-find-text"><span class="cm-find-name">' + esc(app.name) + '</span><span class="cm-find-line">' + esc(app.does) + '</span></span>' +
            '<span class="cm-find-state ' + esc(state) + '">' + esc((STATES[state] || STATES.unchecked)[0]) + '</span></button></li>';
    }

    const CONTROLS = ['back', 'retry', 'more', 'app', 'start', 'wish', 'ask', 'ask-typed', 'open'];

    /** A selector that finds this control again after the body is written anew. */
    function again(el) {
        if (!el.getAttribute) return '';
        for (const name of CONTROLS) {
            const v = el.getAttribute('data-cf-' + name);
            if (v !== null) return '[data-cf-' + name + '="' + v + '"]';
        }
        return el.getAttribute('href') !== null ? 'a[href]' : '.cm-find-title';
    }

    /** `ui`: {row, canCreate, wished, busy, error} */
    function detailHtml(app, ui) {
        const state = ui.row ? 'mine' : (STATES[app.state] ? app.state : 'unchecked');
        const words = STATES[state];
        const button = (attr, label, primary) => '<button type="button" class="cm-btn cc-btn cc-wide' + (primary ? ' primary' : '') + '" ' + attr +
            (ui.busy ? ' disabled' : '') + '>' + label + '</button>';
        const ask = (label, primary) => (ui.canCreate ? button('data-cf-ask="' + esc(app.id) + '"', label, primary) : '');
        let html = '<button type="button" class="cm-btn cc-btn cm-find-back" data-cf-back="1">' +
            '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" aria-hidden="true"><polyline points="15 18 9 12 15 6"/></svg>Back</button>' +
            '<h3 class="cm-find-title" tabindex="-1">' + esc(app.name) + '</h3><p class="cc-lead">' + esc(app.does) + '</p>' +
            '<div class="cc-host"><strong class="cm-find-head">' + words[1] + '</strong><br>' + words[2] + '</div>';
        if (state === 'mine') return html + button('data-cf-open="' + esc(ui.row.id) + '"', 'Open it', true);
        if (ui.error) html += '<div class="cm-notice warn" role="alert">' + esc(ui.error) + '</div>';
        if (app.note) html += '<div class="cm-notice' + (state === 'no' ? '' : ' warn') + '">' + esc(app.note) + '</div>';
        if (state === 'ready' || state === 'try') {
            const link = safeExternalUrl(app.link);
            html += '<div class="cc-step"><strong>How you get the key</strong><ol class="cc-steps">' +
                (app.steps || []).map((s) => '<li>' + esc(s) + '</li>').join('') + '</ol>' +
                '<p class="cc-small">Read on the vendor\'s pages on ' + esc(app.read) + '. Menu names may have changed.</p>' +
                (link ? '<a class="cm-btn cc-btn" href="' + esc(link) + '" target="_blank" rel="noopener noreferrer">Open the page on ' + esc(linkHost(link)) + '</a>' : '') + '</div>';
        }
        if (state === 'ready') {
            html += ui.canCreate ? button('data-cf-start="' + esc(app.id) + '"', ui.busy ? 'Setting up...' : 'Set it up', true) + ask('Ask your agent instead') : '';
        } else if (state === 'try') {
            html += ask('Set it up with your agent', true);
        } else if (state === 'unchecked') {
            html += ask('Let your agent find out', true);
        } else if (state === 'signin') {
            html += ui.wished
                ? '<div class="cm-notice" role="status"><strong>Noted.</strong> Look here again later: this says when it can be connected.</div>'
                : button('data-cf-wish="' + esc(app.id) + '"', 'Tell me when it is ready', true);
        }
        return html;
    }

    function extend(ctrl, deps) {
        const { doc } = deps;
        let index = [];
        let shownHtml = null;
        let held = '';          // the control in the body that had the focus last
        const baseRenderAll = ctrl.renderAll;

        Object.assign(ctrl, {
            finderOpen: false,
            _cf: null,

            /** At "Add a connector": it looks like the search field it opens. */
            findFieldHtml() {
                if (!this.canCreate && !this.testView) return '';
                return '<button type="button" class="cm-find-field" data-cm-find="1">' +
                    '<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><circle cx="11" cy="11" r="7"/><path d="M21 21l-4.3-4.3"/></svg>' +
                    '<span>' + PROMPT + '</span></button>';
            },

            openFinder() {
                if (!doc) return;
                this.closeMenu();
                const directory = this._cf && this._cf.directory;
                this._cf = { directory, query: '', shown: ROWS, app: null, busy: false, error: '', loading: false, failed: false };
                this.finderOpen = true;
                let box = doc.getElementById('cm-finder');
                if (!box) {
                    box = doc.createElement('div');
                    box.id = 'cm-finder';
                    box.setAttribute('role', 'dialog');
                    box.setAttribute('aria-modal', 'true');
                    box.setAttribute('aria-label', 'Find an app');
                    doc.body.appendChild(box);
                }
                box.className = 'cm-modal-backdrop cm-finder-backdrop open';
                box.innerHTML = '<div class="cm-finder"><div class="cm-finder-head">' +
                    '<input type="search" class="cm-find-input" id="cm-find-input" placeholder="' + PROMPT + '" aria-label="' + PROMPT + '" autocomplete="off" autocapitalize="off" spellcheck="false" maxlength="80">' +
                    '<button type="button" class="cm-close-btn" data-cf-close="1" aria-label="Close">&times;</button></div>' +
                    '<div class="cm-finder-body" id="cm-finder-body"></div></div>';
                box.onclick = (e) => {
                    if (e.target === box) this.closeFinder();
                    else this._cfClick(e);
                };
                box.onkeydown = (e) => this._cfKey(e);
                const input = doc.getElementById('cm-find-input');
                if (input) {
                    input.oninput = () => this.findType(input.value);
                    input.focus();          // inside the press, so a phone opens its keyboard
                }
                shownHtml = null;
                held = '';
                this._cfDraw();
                if (!directory) this._cfLoad();
            },

            closeFinder() {
                this.finderOpen = false;
                const box = doc && doc.getElementById('cm-finder');
                if (box) {
                    box.className = 'cm-modal-backdrop cm-finder-backdrop';
                    box.innerHTML = '';
                }
                const plus = doc && doc.getElementById('tp-plus-btn');
                if (plus && plus.focus && !this.modalOpen) plus.focus();
            },

            /** Escape: from an app back to the results, from the results out. */
            finderEscape() {
                if (this._cf.app) this._cfBack();
                else this.closeFinder();
            },

            async _cfLoad() {
                const state = this._cf;
                state.loading = true;
                state.failed = false;
                this._cfDraw();
                try {
                    const r = await this._api(API);
                    const d = r.ok ? await r.json() : null;
                    if (!d || !Array.isArray(d.apps)) throw new Error(LOAD_FAILED);
                    index = indexOf(d);
                    this._cf.directory = d;
                } catch (_) {
                    state.failed = true;
                }
                state.loading = false;
                this._cfDraw();
            },

            findType(value) {
                Object.assign(this._cf, { query: value, shown: ROWS, app: null, error: '' });
                this._cfDraw();
            },

            _cfApp(id) {
                const d = this._cf.directory;
                return d ? d.apps.find((a) => a.id === id) || null : null;
            },

            _cfBody() {
                const f = this._cf;
                if (f.failed) return '<div class="cm-notice warn" role="alert">' + LOAD_FAILED + '</div><button type="button" class="cm-btn cc-btn cc-wide" data-cf-retry="1">Try again</button>';
                if (!f.directory) return '<div class="cm-notice">Loading...</div>';
                const { connectors, logins } = this.model;
                const app = f.app && this._cfApp(f.app);
                if (app) {
                    return detailHtml(app, { row: rowFor(app, connectors, logins), canCreate: this.canCreate, busy: f.busy, error: f.error,
                        wished: (f.directory.wished || []).indexOf(app.id) !== -1 });
                }
                const rows = (apps) => '<ul class="cm-find-list">' + apps.map((a) => rowHtml(a, rowFor(a, connectors, logins) ? 'mine' : a.state)).join('') + '</ul>';
                if (!norm(f.query)) {
                    return '<div class="cm-section-label">Often used</div>' + rows((f.directory.often || []).map((id) => this._cfApp(id)).filter(Boolean)) +
                        '<p class="cc-small">Type a name, or what you need: invoices, texting, calendar.</p>';
                }
                const hits = search(index, f.query);
                if (!hits.length) {
                    return '<div class="cm-notice" role="status">Nothing in the list fits that.</div>' +
                        (this.canCreate ? '<button type="button" class="cm-btn cc-btn cc-wide primary" data-cf-ask-typed="1">Let your agent find out</button>' : '');
                }
                const left = hits.length - f.shown;
                return '<p class="cm-find-count" role="status">' + hits.length + (hits.length === 1 ? ' app' : ' apps') + '</p>' + rows(hits.slice(0, f.shown)) +
                    (left > 0 ? '<button type="button" class="cm-btn cc-btn cc-wide" data-cf-more="1">Show more</button>' : '');
            },

            /** The body only: the field keeps what is typed and where the cursor is. */
            _cfDraw() {
                const body = this.finderOpen && doc.getElementById('cm-finder-body');
                if (!body) return;
                const html = this._cfBody();
                if (html === shownHtml) return;          // a refresh that changes nothing moves nothing
                shownHtml = html;
                const on = doc.activeElement;
                const inside = Boolean(on && (on === body || (body.contains && body.contains(on))));
                if (inside && on !== body) held = again(on);
                body.innerHTML = html;
                if (!inside) return;
                // The focused control was just replaced: back onto its successor, else stay in the box.
                let to = held ? body.querySelector(held) : null;
                if (!to || to.disabled) {
                    body.setAttribute('tabindex', '-1');
                    to = body;
                }
                to.focus({ preventScroll: true });
            },

            _cfShow(id) {
                const app = this._cfApp(id);
                const row = app && rowFor(app, this.model.connectors, this.model.logins);
                if (row && row.kind === 'login') {      // its fields are here already: straight to them, no page in between
                    this.closeFinder();
                    this.openExplorer(null, 'login:' + row.id);
                    return;
                }
                Object.assign(this._cf, { app: id, error: '', listAt: (doc.getElementById('cm-finder-body') || {}).scrollTop || 0 });
                this._cfDraw();
                const body = doc.getElementById('cm-finder-body');
                if (!body) return;
                body.scrollTop = 0;
                const title = body.querySelector && body.querySelector('.cm-find-title');
                if (title) title.focus();
            },

            _cfBack() {
                const from = this._cf.app;
                this._cf.app = null;
                this._cfDraw();
                const body = doc.getElementById('cm-finder-body');
                if (body) body.scrollTop = this._cf.listAt || 0;
                const row = body && body.querySelector && body.querySelector('[data-cf-app="' + from + '"]');
                const to = row || doc.getElementById('cm-find-input');
                if (to && to.focus) to.focus();
            },

            /** Returns the connector's id, or null. */
            async _cfPost(id, what) {
                const f = this._cf;
                if (f.busy) return null;
                f.busy = true;
                f.error = '';
                this._cfDraw();
                let done = null;
                try {
                    const r = await this._api(API + '/' + encodeURIComponent(id) + '/' + what, {
                        method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}'
                    });
                    const d = await r.json().catch(() => ({}));
                    if (!r.ok || !d.ok) throw new Error(d.error || ('That did not work (' + r.status + ')'));
                    done = d;
                } catch (err) {
                    f.error = err.message || 'That did not work';
                }
                f.busy = false;
                this._cfDraw();
                return done;
            },

            async findStart(id) {
                const done = await this._cfPost(id, 'start');
                if (!done) return null;
                await this._ccReload();
                if (this.finderOpen) {
                    this.closeFinder();
                    this.openExplorer(null, 'connector:' + done.id);     // the card with the steps and the way to the key
                }
                return done.id;
            },

            async findWish(id) {
                const done = await this._cfPost(id, 'wish');
                if (done) {
                    this._cf.directory.wished = (this._cf.directory.wished || []).concat(id);
                    this._cfDraw();
                }
                return Boolean(done);
            },

            _cfAsk(name) {
                if (this.startCreate(name)) this.closeFinder();
            },

            _cfClick(e) {
                const hit = (attr) => {
                    const el = e.target.closest('[data-' + attr + ']');
                    return el ? el.getAttribute('data-' + attr) : null;
                };
                let v;
                if (hit('cf-close') !== null) this.closeFinder();
                else if (hit('cf-back') !== null) this._cfBack();
                else if (hit('cf-retry') !== null) this._cfLoad();
                else if (hit('cf-more') !== null) {
                    this._cf.shown += ROWS;
                    this._cfDraw();
                } else if ((v = hit('cf-app')) !== null) this._cfShow(v);
                else if ((v = hit('cf-start')) !== null) this.findStart(v);
                else if ((v = hit('cf-wish')) !== null) this.findWish(v);
                else if ((v = hit('cf-ask')) !== null) this._cfAsk((this._cfApp(v) || {}).name);
                else if (hit('cf-ask-typed') !== null) this._cfAsk(this._cf.query.trim().slice(0, 80));
                else if ((v = hit('cf-open')) !== null) {
                    this.closeFinder();
                    this.openExplorer(null, 'connector:' + v);
                }
            },

            /** Arrows walk the results, Enter in the field opens the first, Tab stays in the box. */
            _cfKey(e) {
                const box = doc.getElementById('cm-finder');
                if (!box || !box.querySelectorAll) return;
                const input = doc.getElementById('cm-find-input');
                const rows = Array.from(box.querySelectorAll('[data-cf-app]'));
                const at = rows.indexOf(doc.activeElement);
                if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
                    if (doc.activeElement !== input && at < 0) return;
                    e.preventDefault();
                    const next = e.key === 'ArrowDown' ? at + 1 : at - 1;
                    const to = next < 0 ? input : rows[Math.min(next, rows.length - 1)];
                    if (to) to.focus();
                } else if (e.key === 'Enter' && doc.activeElement === input) {
                    e.preventDefault();
                    if (norm(this._cf.query) && rows.length) this._cfShow(rows[0].getAttribute('data-cf-app'));
                } else if (e.key === 'Tab') {
                    const all = Array.from(box.querySelectorAll('input, button, a[href]')).filter((el) => !el.disabled);
                    const edge = e.shiftKey ? all[0] : all[all.length - 1];
                    if (all.length && doc.activeElement === edge) {
                        e.preventDefault();
                        all[e.shiftKey ? all.length - 1 : 0].focus();
                    }
                }
            },

            renderAll() {
                baseRenderAll.call(this);
                if (this.finderOpen) this._cfDraw();      // a connector may have arrived meanwhile
            }
        });
        return ctrl;
    }

    const exported = { extend, search, indexOf, rowFor, detailHtml, rowHtml, norm, distance };
    if (typeof module !== 'undefined' && module.exports) module.exports = exported;
    if (root) root.FindAppLib = exported;
})(typeof window !== 'undefined' ? window : null);
