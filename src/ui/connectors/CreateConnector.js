/**
 * CreateConnector: "Create a connector", on top of ConnectorsMenu.
 *
 * The button starts a normal chat turn with the owner's agent. The agent saves a draft on the
 * server; this file shows it as a card. The key is typed on a page with an address of its own
 * (KeyPage.js, routes/key_page.py) where nothing the agent wrote can run. An installation without
 * such an address takes it here, as it does for the built-in ones. views() draws both.
 *
 * Every text in a draft was written by an agent, so all of it goes through escapeHtml.
 * The key is only ever the value of its input field: never in state, never in HTML, never in chat.
 */
(function (root) {
    'use strict';

    const API = '/api/vault/connectors/custom/';
    const ASK_TEXT = 'I want to create a new connector to an app. Please walk me through it.';
    const ASK_NOTE = '[From the app: the steps are at GET http://openvoiceui:5001/mcp/connectors/drafts with your X-Agent-Key header. ' +
        'Read that first. Never ask for the key in the chat.]';
    // What the method says, not more: a GET is a request for information, and what the app does with it is up to the app.
    const ACCESS_WORDS = { read: 'Asks for information', write: 'Changes things', destructive: 'Deletes things' };
    const ASKS_NOTE = '<p class="cc-small">These calls ask for information. We cannot check whether the app also changes something when asked.</p>';
    const VERDICT_WORDS = { pass: 'It works', fail: 'The test did not pass', cannot_tell: 'Not sure yet' };
    const SHARE_WORDS = 'How this app connects may be offered to other users later. Never your key or your data.';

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

    function hostOf(url) {
        try { return new URL(url).hostname; } catch (_) { return ''; }
    }

    /** Text for a connector row that is not a finished connection; '' for every other row. */
    function rowStatus(item) {
        const c = item && item.custom;
        if (!c) return '';
        if (c.state === 'login') return 'Needs a login, not available yet';
        if (c.state === 'draft') return c.replaces ? 'New version, needs your key' : 'Needs your key';
        return c.state === 'needs_key' ? 'Enter the key again' : '';
    }

    const views = (function () {
        const esc = escapeHtml;
        const canChange = (card) => (card.actions || []).some((a) => a.access !== 'read');

        function verdictHtml(v) {
            if (!v || !VERDICT_WORDS[v.verdict]) return '';
            return '<div class="cc-verdict ' + v.verdict + '" role="status"><strong>' + VERDICT_WORDS[v.verdict] + '</strong><br>' +
                esc(String(v.message).replace(/^(It works|Cannot tell yet): /, '')) + '</div>';
        }

        const list = (actions) => '<ul class="cc-can">' + actions.map((a) => '<li>' + esc(a.description) + '</li>').join('') + '</ul>';

        /** "1. Get your key". A connector out of the app list (card.listed) has its steps as a list. */
        function getKeyHtml(card) {
            const docs = safeExternalUrl(card.docs_url);
            const listed = card.listed;
            const steps = listed
                ? '<ol class="cc-steps">' + (listed.steps || []).map((s) => '<li>' + esc(s) + '</li>').join('') + '</ol>' +
                    (listed.note ? '<div class="cm-notice warn">' + esc(listed.note) + '</div>' : '')
                : '<p>' + esc(card.key_help) + '</p>';
            return '<div class="cc-step"><strong>1. Get your key</strong>' + steps +
                (docs ? '<a class="cm-btn cc-btn" href="' + esc(docs) + '" target="_blank" rel="noopener noreferrer">Open the help page</a>' : '') + '</div>';
        }

        /** What the owner has to know before typing a key, in the order they need it. The rest is in detailsHtml. */
        function cardHtml(item) {
            const card = item.custom.card;
            const docsHost = hostOf(safeExternalUrl(card.docs_url));
            let html = '';
            if (card.moved_from) {
                html += '<div class="cm-notice warn"><strong>Your agent changed where the key goes.</strong> Before it was ' + esc(card.moved_from) + '.</div>';
            }
            if (item.custom.replaces) {
                html += '<div class="cm-notice">This is a new version of ' + esc(item.custom.replaces) + '. The one you have keeps working until this one works.</div>';
            }
            html += '<p class="cc-lead">' + esc(card.summary) + '</p>' +
                (card.listed
                    ? '<div class="cm-notice"><strong>From the app list.</strong> Its address and test were read from the vendor\'s own pages on ' +
                        esc(card.listed.checked) + '. Nobody has tried them with your account. Not something you want? Do not enter a key.</div>'
                    : '<div class="cm-notice"><strong>Your agent made this.</strong> It says: ' + esc(card.why) +
                        (card.kind === 'login' ? '' : '<br>Not something you asked for? Do not enter a key.') + '</div>');
            if (card.kind === 'login') {
                return html + '<div class="cm-notice warn"><strong>Needs a login, not available yet.</strong> There is nothing for you to do. It stays in your list.</div>';
            }
            const asks = card.actions.filter((a) => a.access === 'read');
            const changes = card.actions.filter((a) => a.access !== 'read');
            html += '<div class="cc-host">Your key goes only to<div class="cc-host-name">' + esc(card.host) + '</div></div>';
            if (docsHost && card.docs_elsewhere) {
                html += '<div class="cm-notice warn">The help page is on ' + esc(docsHost) + ', but the key goes to ' + esc(card.host) +
                    '. Check that both belong to this app.</div>';
            }
            return html + (asks.length ? '<div class="cc-cans"><strong>Your agent can then</strong>' + list(asks) + ASKS_NOTE + '</div>' : '') +
                (changes.length ? '<div class="cc-cans"><strong>Only if you allow it later</strong>' + list(changes) + '</div>' : '');
        }

        function detailsHtml(item) {
            const card = item.custom.card;
            const docs = safeExternalUrl(card.docs_url);
            const line = (k, v) => (v ? '<p><strong>' + k + '</strong> ' + v + '</p>' : '');
            const pairs = (o) => Object.keys(o || {}).map((k) => esc(k) + ': ' + esc(o[k])).join(', ');
            const test = card.test || {};
            return '<details class="cc-details" data-cc-details="1"><summary>Details</summary>' +
                line('App address:', esc(card.host)) +
                (item.custom.state === 'ready' && !card.listed ? line('Why your agent made this:', esc(card.why)) : '') +
                (card.kind === 'login' ? '' :
                    line('How the key is sent:', esc(card.auth_words)) + line('Note:', esc(card.auth_reason)) +
                    line('Also sent every time:', pairs(card.headers)) +
                    line('Test call:', 'GET ' + esc(test.path) + (pairs(test.query) ? ' with ' + pairs(test.query) : '')) +
                    '<ul class="cc-actions">' + card.actions.map((a) => '<li><span class="cc-access ' + (ACCESS_WORDS[a.access] ? a.access : '') + '">' +
                        esc(ACCESS_WORDS[a.access] || a.access) + ' (' + esc(a.method) + ')</span> ' + esc(a.description) +
                        '<div class="cc-path">' + esc(a.path) + '</div>' +
                        ((a.params || []).length ? '<div class="cc-path">Sends: ' + a.params.map((p) => esc(p.name) +
                            (p.description ? ' (' + esc(p.description) + ')' : '')).join(', ') + '</div>' : '') + '</li>').join('') + '</ul>' +
                    '<p>Your key is stored encrypted.</p>') +
                (docs ? '<p><a href="' + esc(docs) + '" target="_blank" rel="noopener noreferrer">Help page on ' + esc(hostOf(docs)) + '</a></p>' : '') +
                '</details>';
        }

        /** The way to the key page. A page in the app could imitate this button, so it says what to look for there. */
        function keyPageHtml(item, label, cls) {
            const url = safeExternalUrl(item.custom.key_page);
            return '<p class="cc-small">Your key is entered on a page of its own. The address must start with keys- and be exactly <strong>' +
                esc(hostOf(url)) + '</strong></p>' +
                '<a class="cm-btn cc-btn ' + cls + '" href="' + esc(url) + '" target="_blank" rel="noopener">' + label + '</a>';
        }

        /** Why no key can be taken, or ''. */
        function blockedHtml(item) {
            const c = item.custom;
            if (c.key_storage_ready && !(c.key_page_only && !c.key_page)) return '';
            return '<div class="cm-notice warn"><strong>You cannot enter a key at the moment.</strong> Nothing is lost: this stays in your list.</div>';
        }

        /** The owner's choice whether the recipe may be offered to others. */
        function shareBox(attr, on, busy) {
            return '<label class="cc-row cc-share"><input type="checkbox" ' + attr + (on ? ' checked' : '') + (busy ? ' disabled' : '') +
                '><span>' + SHARE_WORDS + '</span></label>';
        }

        /** The box on a finished connector. With a key page, ticking it is only possible there. */
        function shareSwitch(item, busy) {
            const on = item.custom.share === true;
            if (!on && item.custom.key_page) {
                return '<a class="cc-row cc-share" href="' + esc(safeExternalUrl(item.custom.key_page)) + '" target="_blank" rel="noopener">' +
                    '<span class="cc-box" role="img" aria-label="Not ticked."></span><span>' + SHARE_WORDS + '</span></a>';
            }
            return shareBox('data-cc-share="' + esc(item.id) + '"', on, busy);
        }

        /** `share`: what the owner last ticked, when the card is drawn again. */
        function formHtml(item, label, busy, promise, share) {
            const card = item.custom.card;
            const field = (name, text, type) => '<label class="cc-field"><span>' + text + '</span>' +
                '<input type="' + type + '" data-cc-input="' + name + '" autocomplete="' + (type === 'password' ? 'new-password' : 'off') +
                '" autocapitalize="off" spellcheck="false" maxlength="8192"' + (busy ? ' disabled' : '') + '></label>';
            // No name attributes and method post: a form sent by accident carries nothing.
            return '<form class="cc-form" method="post" data-cc-form="' + esc(item.id) + '" data-cc-digest="' + esc(card.digest) + '">' +
                getKeyHtml(card) +
                '<div class="cc-step"><strong>2. Paste it here</strong>' +
                (card.auth_type === 'basic' ? field('username', 'User name', 'text') + field('key', 'Password', 'password') : field('key', 'Your key', 'password')) +
                shareBox('data-cc-input="share"', share === undefined ? item.custom.share === true : share, busy) +
                '<button type="submit" class="cm-btn primary cc-btn cc-wide"' + (busy ? ' disabled' : '') + '>' + (busy ? 'Testing...' : label) + '</button>' +
                '<p class="cc-small">' + promise + '</p></div></form>';
        }

        /** The form's values, taken out of the fields. */
        function takeForm(form) {
            const body = { digest: form.getAttribute('data-cc-digest') };
            form.querySelectorAll('[data-cc-input]').forEach((el) => {
                if (el.type === 'checkbox') {
                    body[el.getAttribute('data-cc-input')] = el.checked === true;
                    return;
                }
                body[el.getAttribute('data-cc-input')] = el.value;
                el.value = '';
            });
            return body;
        }

        function writeSwitch(item, busy) {
            if (!canChange(item.custom.card)) return '';
            const on = item.custom.allow_write;
            const inside = '<span>It may change things</span><span class="cm-switch' + (on ? ' on' : '') + '"></span>';
            if (!on && item.custom.key_page) {      // allowing more is only possible on the key page
                return '<a class="cc-row" href="' + esc(safeExternalUrl(item.custom.key_page)) + '" target="_blank" rel="noopener">' + inside + '</a>';
            }
            return '<button type="button" class="cc-row" role="switch" aria-checked="' + String(on) + '" data-cc-write="' + esc(item.id) + '"' +
                (busy ? ' disabled' : '') + '>' + inside + '</button>' +
                (on ? '<p class="cc-small">Switching the connector off also takes this back.</p>' : '');
        }

        return { verdictHtml, cardHtml, detailsHtml, keyPageHtml, blockedHtml, shareSwitch, formHtml, getKeyHtml, takeForm, writeSwitch, list };
    })();

    function extend(ctrl, deps) {
        const { win, doc } = deps;
        const esc = escapeHtml;
        const { verdictHtml, cardHtml, detailsHtml, keyPageHtml, blockedHtml, shareSwitch, formHtml, getKeyHtml, takeForm, writeSwitch } = views;
        const IN_APP = 'Your key is stored encrypted. Never type it into the chat.';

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

            startCreate(appName) {
                return this._ccSay(appName ? 'I want to connect ' + appName + '. Please walk me through it.' : ASK_TEXT, ASK_NOTE);
            },

            // --- the agent's [CONNECTOR:id] tag ------------------------------------------

            /** Only a notice, whoever started this: a card opens when the owner presses for it. */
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
                this._ccNotice(item);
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
                this._liftToast();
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
                const body = takeForm(form);
                const done = await this._ccRun(id, () => this._ccPost(encodeURIComponent(id) + '/confirm', body));
                if (done) {
                    this._ccEditKey = null;
                    this._toast(done.message);
                }
                this._ccDrawn = null;       // the answer is at the top of the card: go there, on a phone it is out of sight
                this.renderAll();
                return done;
            },

            /** One switch for everything that is not a GET: the existing policy, both of its flags. */
            async _ccSetWrite(id) {
                const item = this.model.connectors.find((c) => c.id === id);
                if (!item || !item.custom) return null;
                const on = !item.custom.allow_write;
                if (on && win && typeof win.confirm === 'function' && !win.confirm('Let your agent change and delete things in ' + item.name + '?')) return null;
                return this._ccRun(id, async () => {
                    const r = await this._api('/api/vault/connectors/' + encodeURIComponent(id) + '/policy', {
                        method: 'PUT',
                        headers: { 'Content-Type': 'application/json' },
                        body: JSON.stringify({ allow_write: on, allow_destructive: on })
                    });
                    const d = await r.json().catch(() => ({}));
                    if (!r.ok) throw new Error(d.error || ('That did not work (' + r.status + ')'));
                    return d;
                });
            },

            async _ccSetShare(id) {
                const item = this.model.connectors.find((c) => c.id === id);
                if (!item || !item.custom) return null;
                return this._ccRun(id, () => this._ccPost(encodeURIComponent(id) + '/share', { share: !item.custom.share }));
            },

            // --- drawing --------------------------------------------------------------------

            _ccDrawerBody(item) {
                const c = item.custom;
                const busy = Boolean(this._busyIds[item.id]);
                const error = this._ccError[item.id] && !(c.card.verdict && c.card.verdict.message === this._ccError[item.id])
                    ? '<div class="cm-notice warn" role="alert">' + esc(this._ccError[item.id]) + '</div>' : '';
                if (c.state === 'login') return cardHtml(item) + detailsHtml(item);
                const help = act(item, 'help', 'Ask your agent for help');
                if (c.state !== 'ready') {
                    return error + verdictHtml(c.card.verdict) + cardHtml(item) +
                        (blockedHtml(item) || (c.key_page ? (c.card.listed ? getKeyHtml(c.card) : '') + keyPageHtml(item, 'Check and enter key', 'primary cc-wide') : formHtml(item, 'Connect', busy, IN_APP))) +
                        help + detailsHtml(item);
                }
                const editing = this._ccEditKey === item.id;
                return error + verdictHtml(c.card.verdict) +
                    '<button type="button" class="cc-row" role="switch" aria-checked="' + String(item.enabled) + '" data-cm-toggle="' + esc(item.id) + '">' +
                    '<span>Your agent can use it</span><span class="cm-switch' + (item.enabled ? ' on' : '') + '"></span></button>' +
                    writeSwitch(item, busy) +
                    // The key form has the same box: one at a time.
                    (editing ? formHtml(item, 'Save new key', busy, IN_APP) : shareSwitch(item, busy)) +
                    '<div class="cc-buttons">' + act(item, 'test', 'Test again') +
                    (editing || c.key_page_only ? '' : act(item, 'edit-key', 'Change key')) + help + '</div>' +
                    (c.key_page ? keyPageHtml(item, 'Change key', '') : '') +
                    detailsHtml(item);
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
                const q = (sel) => (doc && doc.querySelector ? doc.querySelector(sel) : null);
                const before = q('[data-cc-form]');
                const typed = {};
                let focused = '';
                const same = before && (before.getAttribute('data-cc-form') + before.getAttribute('data-cc-digest'));
                if (before) {
                    before.querySelectorAll('[data-cc-input]').forEach((el) => {
                        typed[el.getAttribute('data-cc-input')] = el.type === 'checkbox' ? el.checked : el.value;
                        if (doc.activeElement === el) focused = el.getAttribute('data-cc-input');
                    });
                }
                // Same card as before: keep the place the owner scrolled to and the open Details.
                const stay = this._ccDrawn === this.drawerKey;
                this._ccDrawn = this.drawerKey;
                const top = stay && q('.cm-drawer-body') ? q('.cm-drawer-body').scrollTop : 0;
                const open = stay && q('[data-cc-details]') ? q('[data-cc-details]').open : false;
                baseRender.call(this);
                if (open && q('[data-cc-details]')) q('[data-cc-details]').open = true;
                if (top && q('.cm-drawer-body')) q('.cm-drawer-body').scrollTop = top;
                const after = q('[data-cc-form]');
                if (!after) return;
                after.onsubmit = (e) => {
                    e.preventDefault();
                    this.submitKey(after);
                };
                if (same !== after.getAttribute('data-cc-form') + after.getAttribute('data-cc-digest')) return;
                after.querySelectorAll('[data-cc-input]').forEach((el) => {
                    const name = el.getAttribute('data-cc-input');
                    if (el.type !== 'checkbox') el.value = typed[name] || '';
                    else if (name in typed) el.checked = typed[name];
                    if (name === focused) el.focus({ preventScroll: true });
                });
            },

            _ccClick(e) {
                if (e.target.closest('[data-cc-create]')) {
                    this.startCreate();
                    return true;
                }
                const pol = e.target.closest('[data-cc-write]');
                if (pol) {
                    this._ccSetWrite(pol.getAttribute('data-cc-write'));
                    return true;
                }
                const share = e.target.closest('[data-cc-share]');
                if (share) {
                    this._ccSetShare(share.getAttribute('data-cc-share'));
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
        // The key page is another tab: show what happened there when the owner comes back.
        if (win && typeof win.addEventListener === 'function') {
            win.addEventListener('focus', () => {
                if (ctrl.modalOpen && String(ctrl.drawerKey || '').startsWith('connector:cx_')) ctrl._ccReload();
            });
        }
        return ctrl;
    }

    const exported = { extend, rowStatus, views, escapeHtml, safeExternalUrl };
    if (typeof module !== 'undefined' && module.exports) module.exports = exported;
    if (root) root.CreateConnectorLib = exported;
})(typeof window !== 'undefined' ? window : null);
