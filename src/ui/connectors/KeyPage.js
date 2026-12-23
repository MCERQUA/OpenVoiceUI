/**
 * KeyPage: the one page where an owner types a key (routes/key_page.py), on an address of its own.
 *
 * It is alone there: no app, no canvas page, nothing an agent wrote except the escaped text of the
 * card. It draws with the same views as the app and talks to routes of its own.
 */
(function (root) {
    'use strict';

    const lib = root && root.CreateConnectorLib ? root.CreateConnectorLib : require('./CreateConnector.js');
    const { escapeHtml: esc, views: v } = lib;
    const PROMISE = 'Your agent cannot see this page or your key.';

    function pageHtml(item, ui) {
        const c = item.custom;
        const head = (text) => '<h1>' + text + ' ' + esc(item.name) + '</h1>' +
            (ui.error ? '<div class="cm-notice warn" role="alert">' + esc(ui.error) + '</div>' : '');
        if (c.state === 'login') return head('About') + v.cardHtml(item);
        const stay = '<p class="cc-small">This page works for ' + Number(ui.minutes) + ' minutes. After that, load it again.</p>';
        if (c.state !== 'ready') {
            return head('Connect') + v.verdictHtml(c.card.verdict) + v.cardHtml(item) +
                (v.blockedHtml(item) || v.formHtml(item, 'Connect', ui.busy, PROMISE, ui.share) + stay) + v.detailsHtml(item);
        }
        const changes = c.card.actions.filter((a) => a.access !== 'read');
        const here = { id: item.id, custom: Object.assign({}, c, { key_page: '' }) };     // this is the key page
        return head(c.card.verdict && c.card.verdict.verdict === 'pass' ? 'Connected:' : 'Saved:') + v.verdictHtml(c.card.verdict) +
            (changes.length ? '<div class="cc-cans"><strong>Do you want your agent to do this too?</strong>' + v.list(changes) + '</div>' +
                v.writeSwitch(here, ui.busy) : '') +
            v.shareSwitch(here, ui.busy) +
            '<p class="cc-lead">Done. You can close this page and go back to the app.</p>' +
            (v.blockedHtml(item) || '<details class="cc-details"><summary>Use another key</summary>' + v.formHtml(item, 'Save new key', ui.busy, PROMISE, ui.share) + stay + '</details>') +
            v.detailsHtml(item);
    }

    function start(doc, fetchFn) {
        const node = doc.getElementById('boot');
        const boot = JSON.parse(node.textContent);
        node.parentNode.removeChild(node);
        const page = doc.getElementById('page');
        const ui = { busy: false, error: '', minutes: boot.minutes };
        let item = boot.item;

        function draw() {
            page.innerHTML = pageHtml(item, ui);
        }

        async function send(what, body) {
            if (ui.busy) return;
            ui.busy = true;
            ui.error = '';
            if (what === 'confirm') ui.share = body.share;     // a refused key must not tick the box again
            if (what === 'share') ui.share = undefined;          // the key form follows what is stored now
            draw();
            try {
                const r = await fetchFn('/keys/connector/' + encodeURIComponent(item.id) + '/' + what, {
                    method: 'POST', credentials: 'same-origin', cache: 'no-store',
                    headers: { 'Content-Type': 'application/json', 'X-JB-Staff-Surface': boot.token },
                    body: JSON.stringify(body)
                });
                const d = await r.json().catch(() => ({}));
                if (d.item) item = d.item;
                // A refused key is already on the card, as its verdict.
                if (!r.ok && !(d.verdict && item.custom.card.verdict && item.custom.card.verdict.message === d.message)) {
                    ui.error = d.error || d.message || 'That did not work. Reload this page.';
                }
            } catch (_) {
                ui.error = 'The server did not answer. Check your connection and try again.';
            }
            ui.busy = false;
            draw();
            if (doc.defaultView && doc.defaultView.scrollTo) doc.defaultView.scrollTo(0, 0);
        }

        page.addEventListener('submit', (e) => {
            e.preventDefault();
            send('confirm', v.takeForm(e.target));
        });
        page.addEventListener('click', (e) => {
            if (e.target.closest('[data-cc-write]')) send('write', { allow: !item.custom.allow_write });
            if (e.target.closest('[data-cc-share]')) send('share', { share: !item.custom.share });
        });
        // A phone's keyboard takes half the screen: keep the field in the other half.
        const keep = () => {
            const el = doc.activeElement;
            if (el && el.matches && el.matches('[data-cc-input]')) el.scrollIntoView({ block: 'center' });
        };
        const win = doc.defaultView;
        if (win && win.addEventListener) {
            win.addEventListener('resize', keep);
            if (win.visualViewport) win.visualViewport.addEventListener('resize', keep);
        }
        draw();
    }

    if (typeof module !== 'undefined' && module.exports) module.exports = { pageHtml, start };
    else start(root.document, root.fetch.bind(root));
})(typeof window !== 'undefined' ? window : null);
