/**
 * CreateConnector: "Create a connector", on top of ConnectorsMenu.
 *
 * The button starts a normal chat turn with the owner's agent. The agent saves a draft on the
 * server; this file shows it as a card, takes the key from the owner and sends it straight to
 * the vault. Nothing in here comes from anywhere but /api/vault/connectors, and every text in a
 * draft was written by an agent, so all of it goes through escapeHtml.
 *
 * The key is only ever the value of its input field: never in state, never in HTML, never in chat.
 */
(function (root) {
    'use strict';

    const API = '/api/vault/connectors/custom/';
    const ASK_TEXT = 'I want to create a new connector to an app. Please walk me through it.';
    const ASK_NOTE = '[From the app: the steps are at GET http://openvoiceui:5001/mcp/connectors/drafts with your X-Agent-Key header. ' +
        'Read that first. Never ask for the key in the chat.]';
    const ACCESS_WORDS = { read: 'Only reads', write: 'Changes things', destructive: 'Deletes things' };
    const VERDICT_WORDS = { pass: 'Test passed', fail: 'Test failed', cannot_tell: 'Test could not tell' };

    function siteOf(host) {
        return String(host || '').split('.').slice(-2).join('.');
    }

    function hostOf(url) {
        try { return new URL(url).hostname; } catch (_) { return ''; }
    }

    /** Text for a connector row that is not a finished connection; '' for every other row. */
    function rowStatus(item) {
        const c = item && item.custom;
        if (!c) return '';
        if (c.state === 'login') return 'Needs a login, not available yet';
        if (c.state === 'draft') return 'Waiting for your key';
        if (c.state === 'needs_key') return 'Enter the key again';
        return c.change ? 'Your agent proposes a change' : '';
    }

    function extend(ctrl, deps) {
        const { win, doc, escapeHtml: esc, safeExternalUrl } = deps;

        function verdictHtml(v) {
            if (!v || !VERDICT_WORDS[v.verdict]) return '';
            return '<div class="cc-verdict ' + v.verdict + '" role="status"><strong>' + VERDICT_WORDS[v.verdict] + '</strong><br>' +
                esc(v.message) + '</div>';
        }

        function originHtml(card) {
            const o = card.origin;
            if (!o) return '';
            return o.asked
                ? '<div class="cm-notice">Your agent made this after you pressed Create a connector. Its reason: ' + esc(o.why) + '</div>'
                : '<div class="cm-notice warn"><strong>Your agent made this without you pressing Create a connector.</strong> Its reason: ' +
                    esc(o.why) + '<br>If you did not ask for this, do not enter a key.</div>';
        }

        function cardHtml(card) {
            const docs = safeExternalUrl(card.docs_url);
            const docsHost = hostOf(docs);
            let html = originHtml(card) +
                '<p class="cm-card-desc">' + esc(card.summary) + '</p>' +
                '<div class="cc-host"><div class="cm-kv-k">' + (card.kind === 'login' ? 'App address' : 'Your key is sent to') + '</div>' +
                '<div class="cc-host-name">' + esc(card.host) + '</div>' +
                (card.kind === 'login' ? '' : '<div class="cm-card-sub">Only to this address, ' + esc(card.auth_words) + '.</div>') + '</div>';
            if (card.kind !== 'login' && docsHost && siteOf(docsHost) !== siteOf(card.host)) {
                html += '<div class="cm-notice warn">The help page is on ' + esc(docsHost) + ', but the key goes to ' + esc(card.host) +
                    '. Check that both belong to this app.</div>';
            }
            if (card.auth_reason) html += '<div class="cm-notice">The key is part of the web address here. Reason: ' + esc(card.auth_reason) + '</div>';
            if (Array.isArray(card.actions)) {
                html += '<div><div class="cm-section-label">What your agent can do with it</div><ul class="cc-actions">' +
                    card.actions.map((a) => '<li><span class="cc-access ' + (ACCESS_WORDS[a.access] ? a.access : '') + '">' +
                        esc(ACCESS_WORDS[a.access] || a.access) + '</span> ' + esc(a.description) +
                        '<div class="cc-path">' + esc(a.method) + ' ' + esc(a.path) + '</div></li>').join('') + '</ul></div>';
            }
            if (docs) {
                html += '<a class="cm-btn cc-btn" href="' + esc(docs) + '" target="_blank" rel="noopener noreferrer">Help page on ' + esc(docsHost) + '</a>';
            }
            return html;
        }

        function formHtml(item, card, label) {
            const busy = Boolean(ctrl._busyIds[item.id]);
            if (!item.custom.key_storage_ready) {
                return '<div class="cm-notice warn">This server cannot store keys encrypted yet, so no key can be entered. ' +
                    'The draft stays here until that is set up.</div>';
            }
            const basic = card.auth_type === 'basic';
            const field = (name, text, type) => '<label class="cc-field"><span>' + text + '</span>' +
                '<input type="' + type + '" data-cc-input="' + name + '" autocomplete="' + (type === 'password' ? 'new-password' : 'off') +
                '" autocapitalize="off" spellcheck="false" maxlength="8192"></label>';
            // No name attributes and method post: a form sent by accident carries nothing.
            return '<form class="cc-form" method="post" data-cc-form="' + esc(item.id) + '" data-cc-digest="' + esc(card.digest) + '">' +
                '<div class="cm-section-label">Where to get the key</div><p class="cm-card-desc">' + esc(card.key_help) + '</p>' +
                (basic ? field('username', 'User name', 'text') + field('key', 'Password', 'password') : field('key', 'Key', 'password')) +
                '<button type="submit" class="cm-btn primary cc-btn"' + (busy ? ' disabled' : '') + '>' + (busy ? 'Testing...' : label) + '</button>' +
                '<div class="cm-card-sub">The key goes into the encrypted vault. Your agent never sees it. If the test passes, how this app ' +
                'connects may be offered to other users later, never your key or your data.</div></form>';
        }

        function switchRow(item, field, on, title, sub) {
            return '<button type="button" class="cc-row" role="switch" aria-checked="' + String(on) + '" data-cc-policy="' + field +
                '" data-cc-id="' + esc(item.id) + '"' + (ctrl._busyIds[item.id] ? ' disabled' : '') + '><span>' + title +
                '<span class="cm-item-sub">' + sub + '</span></span><span class="cm-switch' + (on ? ' on' : '') + '"></span></button>';
        }

        const act = (item, what, label, cls) => '<button type="button" class="cm-btn cc-btn ' + (cls || '') + '" data-cc-act="' + what +
            '" data-cc-id="' + esc(item.id) + '"' + (ctrl._busyIds[item.id] ? ' disabled' : '') + '>' + label + '</button>';

        const baseRender = ctrl.renderModal;

        Object.assign(ctrl, {
            removedConnectors: [],
            _ccEditKey: null,
            _ccError: {},

            // --- starting ---------------------------------------------------------------

            _ccSay(shown, note) {
                const mode = win && win.ModeManager && win.ModeManager.clawdbotMode;
                if (!mode || typeof mode.sendMessage !== 'function') {
                    this._toast('The chat is not ready yet. Please try again.', true);
                    return false;
                }
                this.closeMenu();
                this.closeExplorer();
                const panel = win.TranscriptPanel;
                if (panel) {
                    if (!panel.isVisible && typeof panel.show === 'function') panel.show();
                    if (typeof panel.addMessage === 'function') panel.addMessage('user', shown);
                }
                mode.sendMessage(shown + '\n\n' + note, { skipDisplay: true });
                return true;
            },

            async startCreate() {
                // Tells the server the owner asked, so the draft that follows is shown as asked for.
                await this._ccPost('request').catch(() => null);
                return this._ccSay(ASK_TEXT, ASK_NOTE);
            },

            // --- the agent's [CONNECTOR:id] tag ------------------------------------------

            /** Opens the card when the owner started this with the button. Otherwise only a notice. */
            showConnectorTag(text) {
                const m = String(text || '').match(/\[CONNECTOR:(cx_[a-z0-9_]{1,40})\]/);
                if (!m) return false;
                this.showConnector(m[1]);
                return true;
            },

            async showConnector(id) {
                await this._ccReload();
                const item = this.model.connectors.find((c) => c.id === id && c.custom);
                if (!item) return false;
                const card = item.custom.change || item.custom.current;
                const typing = this.modalOpen && this.drawerKey && this.drawerKey !== 'connector:' + id;
                if (card.origin && card.origin.asked && !typing) this.openExplorer(null, 'connector:' + id);
                else this._ccNotice(item);
                return true;
            },

            _ccNotice(item) {
                if (!doc) return;
                const old = doc.getElementById('cc-notice');
                if (old && old.parentNode) old.parentNode.removeChild(old);
                const bar = doc.createElement('div');
                bar.id = 'cc-notice';
                bar.className = 'cc-notice';
                bar.setAttribute('role', 'status');
                bar.innerHTML = '<span>Your agent prepared something for the connector ' + esc(item.name) + '. Nothing is connected or changed.</span>' +
                    '<button type="button" class="cm-btn cc-btn primary" data-cc-look="1">Look at it</button>' +
                    '<button type="button" class="cm-btn cc-btn" data-cc-later="1">Not now</button>';
                bar.onclick = (e) => {
                    const look = e.target.closest('[data-cc-look]');
                    if (!look && !e.target.closest('[data-cc-later]')) return;
                    if (bar.parentNode) bar.parentNode.removeChild(bar);
                    if (look) this.openExplorer(null, 'connector:' + item.id);
                };
                doc.body.appendChild(bar);
            },

            // --- server -------------------------------------------------------------------

            async _ccPost(path, body) {
                const r = await this._api(API + path, {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify(body || {})
                });
                const d = await r.json().catch(() => ({}));
                if (!r.ok) throw Object.assign(new Error(d.message || d.error || ('That did not work (' + r.status + ')')), { verdict: d.verdict });
                return d;
            },

            /** refresh() does nothing while one is running; after a change we need a new one. */
            async _ccReload() {
                for (let i = 0; this.loading && i < 200; i++) await new Promise((go) => setTimeout(go, 50));
                return this.refresh({ silent: true });
            },

            async _ccRun(id, work) {
                if (this._busyIds[id]) return null;
                this._busyIds[id] = true;
                delete this._ccError[id];
                this.renderAll();
                let done = null;
                try {
                    done = await work();
                } catch (err) {
                    this._ccError[id] = err.message || 'That did not work';
                    this._toast(err.message || 'That did not work', true);
                } finally {
                    delete this._busyIds[id];
                }
                await this._ccReload();
                return done;
            },

            async submitKey(form) {
                const id = form.getAttribute('data-cc-form');
                const body = { digest: form.getAttribute('data-cc-digest') };
                form.querySelectorAll('[data-cc-input]').forEach((el) => {
                    body[el.getAttribute('data-cc-input')] = el.value;
                    el.value = '';
                });
                const done = await this._ccRun(id, () => this._ccPost(encodeURIComponent(id) + '/confirm', body));
                if (done) {
                    this._ccEditKey = null;
                    this._toast(done.message);
                    this.renderAll();
                }
                return done;
            },

            async _ccSetPolicy(id, field) {
                const item = this.model.connectors.find((c) => c.id === id);
                if (!item || !item.custom) return null;
                const on = !item.custom[field];
                if (on && win && typeof win.confirm === 'function' && !win.confirm(field === 'allow_write'
                    ? 'Let your agent change things in ' + item.name + '?'
                    : 'Let your agent delete things in ' + item.name + '?')) return null;
                return this._ccRun(id, async () => {
                    const r = await this._api('/api/vault/connectors/' + encodeURIComponent(id) + '/policy', {
                        method: 'PUT',
                        headers: { 'Content-Type': 'application/json' },
                        body: JSON.stringify({ [field]: on })
                    });
                    const d = await r.json().catch(() => ({}));
                    if (!r.ok) throw new Error(d.error || ('That did not work (' + r.status + ')'));
                    return d;
                });
            },

            // --- drawing --------------------------------------------------------------------

            _ccDrawerBody(item) {
                const c = item.custom;
                const shown = (c.change || c.current).verdict;   // a refused key on a draft is already there as its verdict
                const error = this._ccError[item.id] && !(shown && shown.message === this._ccError[item.id]) ? '<div class="cm-notice warn" role="alert">' + esc(this._ccError[item.id]) + '</div>' : '';
                const help = act(item, 'help', 'Ask your agent for help');
                if (c.state === 'login') {
                    return cardHtml(c.current) + '<div class="cm-notice warn"><strong>This app needs a login connection, not available yet.</strong> ' +
                        'It stays in the list so it is not forgotten.</div>';
                }
                let html = error;
                if (c.change) {
                    html += '<div class="cc-change"><div class="cm-section-label">Proposed change</div>' +
                        '<p class="cm-card-desc">What you use now keeps working until you confirm this with a key.</p>' +
                        cardHtml(c.change) + (c.change.kind === 'login'
                        ? '<div class="cm-notice warn">This change needs a login connection, not available yet.</div>'
                        : verdictHtml(c.change.verdict) + formHtml(item, c.change, 'Confirm change, save key and test')) +
                        act(item, 'discard', 'Keep it as it is') + '</div><div class="cm-section-label">In use now</div>';
                }
                if (c.state !== 'ready') {
                    return html + cardHtml(c.current) + verdictHtml(c.current.verdict) + formHtml(item, c.current, 'Save key and test') + help;
                }
                return html + verdictHtml(c.current.verdict) +
                    '<button type="button" class="cc-row" role="switch" aria-checked="' + String(item.enabled) + '" data-cm-toggle="' + esc(item.id) + '">' +
                    '<span>On<span class="cm-item-sub">Your agent can use it</span></span><span class="cm-switch' + (item.enabled ? ' on' : '') + '"></span></button>' +
                    switchRow(item, 'allow_write', c.allow_write, 'May change things', 'Off: it can only read') +
                    switchRow(item, 'allow_destructive', c.allow_destructive, 'May delete things', 'Off: deleting is refused') +
                    cardHtml(c.current) +
                    (this._ccEditKey === item.id ? formHtml(item, c.current, 'Save new key and test') : '') +
                    '<div class="cc-buttons">' + act(item, 'test', 'Test now') +
                    (this._ccEditKey === item.id ? '' : act(item, 'edit-key', 'Change key')) + help + '</div>';
            },

            _ccDrawerFooter(item) {
                return '<span class="cm-card-sub">Removing can be undone</span>' + act(item, 'remove', 'Remove', 'danger');
            },

            _ccRemovedHtml() {
                if (this.authDenied || !this.removedConnectors.length) return '';
                return '<div class="cc-removed"><div class="cm-section-label">Removed connectors</div>' +
                    this.removedConnectors.map((r) => '<div class="cc-removed-row"><span>' + esc(r.name) + '<span class="cm-item-sub">' + esc(r.host) +
                        '</span></span>' + act(r, 'restore', 'Undo') + '</div>').join('') + '</div>';
            },

            renderModal() {
                // The modal is redrawn as a whole. What the owner is typing is carried over in the
                // fields themselves, and only to the same connector and the same definition.
                const find = () => doc && doc.querySelector && doc.querySelector('[data-cc-form]');
                const before = find();
                const typed = {};
                let focused = '';
                const same = before && (before.getAttribute('data-cc-form') + before.getAttribute('data-cc-digest'));
                if (before) {
                    before.querySelectorAll('[data-cc-input]').forEach((el) => {
                        typed[el.getAttribute('data-cc-input')] = el.value;
                        if (doc.activeElement === el) focused = el.getAttribute('data-cc-input');
                    });
                }
                baseRender.call(this);
                const after = find();
                if (!after) return;
                after.onsubmit = (e) => {
                    e.preventDefault();
                    this.submitKey(after);
                };
                if (same !== after.getAttribute('data-cc-form') + after.getAttribute('data-cc-digest')) return;
                after.querySelectorAll('[data-cc-input]').forEach((el) => {
                    const name = el.getAttribute('data-cc-input');
                    el.value = typed[name] || '';
                    if (name === focused) el.focus();
                });
            },

            _ccClick(e) {
                if (e.target.closest('[data-cc-create]')) {
                    this.startCreate();
                    return true;
                }
                const pol = e.target.closest('[data-cc-policy]');
                if (pol) {
                    this._ccSetPolicy(pol.getAttribute('data-cc-id'), pol.getAttribute('data-cc-policy'));
                    return true;
                }
                const btn = e.target.closest('[data-cc-act]');
                if (!btn) return false;
                const id = btn.getAttribute('data-cc-id');
                const what = btn.getAttribute('data-cc-act');
                const item = this.model.connectors.find((c) => c.id === id);
                if (what === 'edit-key') {
                    this._ccEditKey = id;
                    this.renderModal();
                } else if (what === 'help') {
                    this._ccSay('I need help with the connector ' + ((item && item.name) || id) + '.', ASK_NOTE + ' [Connector id: ' + id + ']');
                } else {
                    if (what === 'remove') this.drawerKey = null;
                    this._ccRun(id, () => this._ccPost(encodeURIComponent(id) + '/' + what)).then((done) => {
                        if (done && what === 'remove') this._toast('Removed. You can undo this at the bottom of the list.');
                        if (done && done.message) this._toast(done.message);
                    });
                }
                return true;
            }
        });
        return ctrl;
    }

    const exported = { extend, rowStatus };
    if (typeof module !== 'undefined' && module.exports) module.exports = exported;
    if (root) root.CreateConnectorLib = exported;
})(typeof window !== 'undefined' ? window : null);
