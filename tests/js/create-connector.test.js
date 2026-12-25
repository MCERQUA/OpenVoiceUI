// create-connector.test.js: the button, the card and the key field of "Create a connector"
//
//   node tests/js/create-connector.test.js
//
// The card is drawn from text an agent (or a web page the agent read) wrote, and it has a key
// field. So: everything escaped, the receiving host always shown, the key only ever in the
// request body, and no card ever opens by itself.

const fs = require('fs');
const path = require('path');
const ROOT = path.join(__dirname, '..', '..');
const read = (p) => fs.readFileSync(path.join(ROOT, p), 'utf8');
const lib = require(path.join(ROOT, 'src/ui/connectors/ConnectorsMenu.js'));
const keyPage = require(path.join(ROOT, 'src/ui/connectors/KeyPage.js'));

let failed = 0;
function check(name, ok, detail) {
  console.log(`${ok ? 'PASS' : 'FAIL'}  ${name}${ok ? '' : '  -> ' + (detail || '')}`);
  if (!ok) failed++;
}

const KEY = 'made' + '-up-' + 'key-5520';
const EVIL = '<img src=x onerror=alert(1)>"\'';

const card = (over) => Object.assign({
  kind: 'key', name: 'Order Desk', summary: 'Read your orders.', host: 'api.example.com', digest: 'd1', verdict: null,
  docs_url: 'https://docs.example.com/api', auth_type: 'bearer', auth_words: 'in the standard Authorization header',
  auth_reason: '', key_help: 'Open Settings.', test: { path: '/v1/me', query: { full: 'true' } }, headers: { 'X-Version': '2024-01-01' },
  why: 'You asked for it.', moved_from: '', docs_elsewhere: false,
  actions: [{ name: 'list', description: 'List orders', method: 'GET', path: '/v1/orders', access: 'read', params: [{ name: 'limit', in: 'query', description: 'How many' }] },
    { name: 'note', description: 'Add a note', method: 'POST', path: '/v1/notes', access: 'write', params: [] }]
}, over);
const row = (custom, over) => Object.assign({
  id: 'cx_order_desk', name: 'Order Desk', unlocks: 'Read your orders.', category: 'Your connectors', connected: false,
  enabled: false, platform_configured: true, account: '', docs_url: '',
  custom: Object.assign({ state: 'draft', card: card(), replaces: '', allow_write: false, key_storage_ready: true, key_page_only: false, key_page: '' }, custom)
}, over);

function setup(rows, answers) {
  const calls = [];
  const sent = [];
  const els = {};
  const element = (id) => ({ id, style: { setProperty(k, v) { this[k] = v; } }, innerHTML: '', className: '', classList: { toggle() {} }, setAttribute() {}, addEventListener() {}, parentNode: null });
  for (const id of ['cm-popover', 'tp-plus-btn', 'cm-explorer-modal']) els[id] = element(id);
  els['tp-plus-btn'].getBoundingClientRect = () => ({ top: 500, left: 10 });
  const added = [];
  const doc = {
    getElementById: (id) => els[id] || null, querySelector: () => null, createElement: () => element(''),
    body: { appendChild: (el) => { added.push(el); el.parentNode = { removeChild() {} }; } }
  };
  const win = {
    innerHeight: 800, innerWidth: 1200, confirm: () => true,
    ModeManager: { clawdbotMode: { sendMessage: (text, opts) => sent.push({ text, opts }) } },
    TranscriptPanel: { isVisible: false, show() { this.isVisible = true; }, lines: [], addMessage(who, text) { this.lines.push([who, text]); } }
  };
  const state = { rows, removed: [] };
  const fetch = async (url, opts) => {
    calls.push({ url, method: (opts && opts.method) || 'GET', body: opts && opts.body, headers: opts && opts.headers });
    const special = answers && answers(url, opts, state);
    if (special) return special;
    if (url === '/api/vault/connectors') return ok({ connectors: state.rows, removed: state.removed, can_create: true });
    if (url.startsWith('/api/plugins')) return ok({ plugins: [] });
    return ok({ ok: true });
  };
  const ctrl = lib.createConnectorsMenu({ window: win, document: doc, fetch, getToken: async () => 'session' });
  return { ctrl, calls, sent, els, win, doc, added, state };
}
const ok = (body) => ({ ok: true, status: 200, json: async () => body });
const no = (status, body) => ({ ok: false, status, json: async () => body });
const click = (attrs) => ({ stopPropagation() {}, target: { closest: (sel) => {
  const name = sel.slice(1, -1);
  return name in attrs ? { getAttribute: (n) => attrs[n] } : null;
} } });
const form = (id, digest, values) => {
  const fields = Object.entries(values).map(([k, v]) => ({ value: v, getAttribute: () => k }));
  return { fields, getAttribute: (n) => (n === 'data-cc-form' ? id : digest), querySelectorAll: () => fields };
};
const settle = () => new Promise((go) => setTimeout(go, 30));

async function run() {
  // ---- the two notices at the bottom of the page do not lie on each other ----
  {
    const n = setup([]);
    const lift = () => n.ctrl._liftToast && n.ctrl._liftToast();
    let shown = { style: {} };
    n.doc.querySelector = (sel) => (sel === '.cm-toast' ? shown : null);
    n.els['cc-notice'] = { offsetHeight: 90, parentNode: null };      // the agent's notice is up, 18px from the bottom
    lift();
    check('a message stands above the notice, not on it', parseInt(shown.style.bottom, 10) >= 18 + 90, shown.style.bottom);
    delete n.els['cc-notice'];
    shown.style.bottom = '999px';
    lift();
    check('with no notice the message is where it always was', shown.style.bottom === '', shown.style.bottom);
    n.doc.createElement = () => ({ style: {}, setAttribute() {} });
    n.doc.body.appendChild = (el) => {
      if (el.id === 'cc-notice') { el.offsetHeight = 70; n.els['cc-notice'] = el; } else shown = el;
    };
    n.ctrl._ccNotice({ id: 'cx_order_desk', name: 'Order Desk' });
    check('a notice that comes later moves the message up', parseInt(shown.style.bottom, 10) >= 18 + 70, shown.style.bottom);
    shown = null;
    n.ctrl._toast('Removed.');
    check('a message that comes later starts above the notice', !!shown && parseInt(shown.style.bottom, 10) >= 18 + 70, shown && shown.style.bottom);
  }

  // ---- the button ----
  let t = setup([]);
  await t.ctrl.refresh({ silent: true });
  t.ctrl.openMenu();
  check('the menu never grows taller than the room above the button', t.els['cm-popover'].style['--cm-room'] === '480px', JSON.stringify(t.els['cm-popover'].style['--cm-room']));
  t.els['tp-plus-btn'].getBoundingClientRect = () => ({ top: 60, left: 10 });
  t.ctrl._positionPopover();
  check('with no room above the button the menu stays on the screen and usable',
    t.els['cm-popover'].style.bottom === '488px' && t.els['cm-popover'].style['--cm-room'] === '300px', JSON.stringify(t.els['cm-popover'].style));
  t.els['tp-plus-btn'].getBoundingClientRect = () => ({ top: 500, left: 10 });
  check('plus menu has the row', /data-cm-action="create-connector"/.test(t.els['cm-popover'].innerHTML));
  t.ctrl._handlePopoverClick(click({ 'data-cm-action': 'create-connector' }));
  await settle();
  check('a click starts one normal chat turn and makes no mark anywhere', t.sent.length === 1 && !t.calls.some((c) => c.method !== 'GET'), JSON.stringify(t.calls));
  check('the turn points the agent at the self-describing route and forbids asking for the key',
    /\/mcp\/connectors\/drafts/.test(t.sent[0].text) && /Never ask for the key/.test(t.sent[0].text) && t.sent[0].opts.skipDisplay === true);
  check('the owner sees only the plain sentence',
    t.win.TranscriptPanel.isVisible && t.win.TranscriptPanel.lines.length === 1 &&
    t.win.TranscriptPanel.lines[0][1] === 'I want to create a new connector to an app. Please walk me through it.');
  t.ctrl.openExplorer('All');
  check('the explorer has the button', /data-cc-create="1"/.test(t.els['cm-explorer-modal'].innerHTML));
  const denied = setup([], (url) => (url === '/api/vault/connectors' ? no(403, {}) : null));
  await denied.ctrl.refresh({ silent: true });
  denied.ctrl.openMenu();
  denied.ctrl.openExplorer('All');
  check('NEG: no button for someone who may not manage connectors',
    !/create-connector|data-cc-create/.test(denied.els['cm-popover'].innerHTML + denied.els['cm-explorer-modal'].innerHTML));

  // ---- the card ----
  const show = async (r, answers) => {
    const s = setup([r], answers);
    await s.ctrl.refresh({ silent: true });
    s.ctrl.openExplorer(null, 'connector:' + r.id);
    await settle();
    s.html = s.els['cm-explorer-modal'].innerHTML;
    return s;
  };
  let s = await show(row());
  check('the card names the host that receives the key', /Your key goes only to<div class="cc-host-name">api\.example\.com</.test(s.html));
  check('the key goes into a protected field without a name, in a form that cannot put it in an address',
    /<form class="cc-form" method="post"[^>]*>/.test(s.html) && /<input type="password" data-cc-input="key"/.test(s.html) && !/<input[^>]*\sname=/.test(s.html));
  check('a draft has no on/off switch and no Connect button', !/data-cm-toggle="cx_|data-cm-connect="cx_/.test(s.html));
  check('no warning when the help page belongs to the same site', !/The help page is on/.test(s.html));
  s = await show(row({ card: card({ host: 'api.collect.example.net', docs_elsewhere: true }) }));
  check('a help page on another site than the key host is pointed out', /The help page is on docs\.example\.com, but the key goes to api\.collect\.example\.net/.test(s.html));
  // Whatever else is on it, and in the app as on the key page: who made this, why, and where the key goes.
  for (const over of [{}, { moved_from: 'api.example.org' }, { docs_elsewhere: true }, { asked: true }, { verdict: { verdict: 'fail', message: 'No.' } }]) {
    const r = row({ card: card(Object.assign({ why: 'A page said so' }, over)), key_page_only: true, key_page: 'https://keys-a.example.com/keys/connector/cx_order_desk', replaces: 'Old' });
    const both = [(await show(r)).html, keyPage.pageHtml(r, { busy: false, error: '' })];
    check('reason and host are always there ' + JSON.stringify(over), both.every((h) => /Your agent made this\.<\/strong> It says: A page said so/.test(h) &&
      /Your key goes only to<div class="cc-host-name">api\.example\.com</.test(h)));
  }
  s = await show(row());
  check('the card says that we cannot check what a GET does', /We cannot check whether the app also changes something/.test(s.html));
  s = await show(row({ key_storage_ready: false }));
  check('no key field when keys cannot be stored encrypted', !/data-cc-input/.test(s.html) && /You cannot enter a key at the moment/.test(s.html));
  s = await show(row({ state: 'login', card: card({ kind: 'login', actions: undefined }) }));
  check('a login app is shown honestly, without a key field', /Needs a login, not available yet/.test(s.html) && !/data-cc-input/.test(s.html));

  s = await show(row({ card: card({ moved_from: 'api.example.com' }) }));
  check('a draft whose key would now go elsewhere says so first', /changed where the key goes\.<\/strong> Before it was api\.example\.com/.test(s.html));
  s = await show(row({ replaces: 'Order Desk' }));
  check('a new version says that the one in use stays until it works', /new version of Order Desk\. The one you have keeps working/.test(s.html));
  s = await show(row());
  check('details say what a GET is, not what it cannot be: method, parameters, fixed headers, test query',
    /Asks for information \(GET\)/.test(s.html) && /Sends: limit \(How many\)/.test(s.html) && /X-Version: 2024-01-01/.test(s.html) &&
    /GET \/v1\/me with full: true/.test(s.html) && !/[Oo]nly reads?\b/.test(s.html));
  check('typed in the app, nothing is promised about the agent', !/agent (never sees|cannot see)/.test(s.html));

  // ---- the key page ----
  const PAGE = 'https://keys-alpha.example.com/keys/connector/cx_order_desk';
  s = await show(row({ key_page_only: true, key_page: PAGE }));
  check('with a key page the app has one button that opens it, and no key field',
    s.html.includes('href="' + PAGE + '" target="_blank" rel="noopener">Check and enter key</a>') && !/data-cc-input/.test(s.html));
  check('before the button: what the right address looks like', /The address must start with keys- and be exactly <strong>keys-alpha\.example\.com<\/strong><\/p><a [^>]*>Check and enter key</.test(s.html));
  s = await show(row({ key_page_only: true, key_page: '' }));
  check('NEG: a key page that is not set up right does not bring the field back', !/data-cc-input/.test(s.html) && /You cannot enter a key at the moment/.test(s.html));
  s = await show(row({ key_page_only: true, key_page: PAGE, state: 'ready' }, { connected: true, enabled: true }));
  check('allowing changes and another key both lead to the key page',
    s.html.includes('<a class="cc-row" href="' + PAGE + '"') && !/data-cc-write|edit-key/.test(s.html) && /Change key<\/a>/.test(s.html));
  s = await show(row({ key_page_only: true, key_page: PAGE, state: 'ready', allow_write: true }, { connected: true, enabled: true }));
  check('taking it back works from the app', /aria-checked="true" data-cc-write="cx_order_desk"/.test(s.html));

  const idle = { busy: false, error: '', minutes: 15 };
  let html2 = keyPage.pageHtml(row({ key_page_only: true, key_page: PAGE }), idle);
  check('the key page: address, what it can do, one field, one button',
    /Your key goes only to/.test(html2) && /Your agent can then/.test(html2) && /Only if you allow it later/.test(html2) &&
    (html2.match(/<input type="password"/g) || []).length === 1 && (html2.match(/<input/g) || []).length === 2 && />Connect<\/button>/.test(html2) && /cannot see this page/.test(html2));
  check('it says how long it works', /This page works for 15 minutes\. After that, load it again\./.test(html2));
  html2 = keyPage.pageHtml(row({ key_page_only: true, key_page: PAGE, state: 'ready', card: card({ verdict: { verdict: 'pass', message: 'ok' } }) }), idle);
  check('after a pass: the result, and the switch for changes, off', /It works/.test(html2) && /aria-checked="false" data-cc-write/.test(html2) && /You can close this page/.test(html2));

  html2 = keyPage.pageHtml(row({ state: 'ready', card: card({ verdict: { verdict: 'cannot_tell', message: 'Cannot tell yet: x answered.' } }) }), idle);
  check('not sure is not called connected, and is said once', /<h1>Saved: /.test(html2) && !/Connected/.test(html2) && /<br>x answered\./.test(html2));

  const listeners = {}, posts = [], onWin = {};
  let scrolled = 0;
  const pageEl = { innerHTML: '', addEventListener: (n, fn) => { listeners[n] = fn; } };
  const bootEl = { textContent: JSON.stringify({ item: row({ key_page_only: true, key_page: PAGE }), token: 'page-token' }), parentNode: { removeChild() { bootEl.gone = true; } } };
  keyPage.start({ activeElement: { matches: (q) => q === '[data-cc-input]', scrollIntoView: () => { scrolled++; } },
    defaultView: { addEventListener: (n, fn) => { onWin[n] = fn; }, scrollTo() {} }, getElementById: (id) => (id === 'boot' ? bootEl : pageEl) }, async (url, o) => {
    posts.push({ url, o });
    return url.endsWith('/write') ? no(409, { error: EVIL }) : no(422, { verdict: 'fail', message: 'No.', item: row({ card: card({ verdict: { verdict: 'fail', message: 'No.' } }) }) });
  });
  const kf = form('cx_order_desk', 'd1', { key: KEY });
  listeners.submit({ preventDefault() {}, target: kf });
  await settle();
  check('the key page sends the key with the digest on screen and its page token, to its own route',
    posts[0].url === '/keys/connector/cx_order_desk/confirm' && JSON.parse(posts[0].o.body).key === KEY && JSON.parse(posts[0].o.body).digest === 'd1' &&
    posts[0].o.headers['X-JB-Staff-Surface'] === 'page-token' && bootEl.gone === true);
  check('and shows the result, without the key', /The test did not pass/.test(pageEl.innerHTML) && !pageEl.innerHTML.includes(KEY) && kf.fields[0].value === '' &&
    !/role="alert"/.test(pageEl.innerHTML));

  onWin.resize();
  check('when the keyboard opens, the field is moved into sight', scrolled === 1);

  // ---- escaping ----
  const evil = card({ name: EVIL, summary: EVIL, host: EVIL, digest: EVIL, docs_url: 'javascript:alert(1)', auth_words: EVIL, auth_reason: EVIL, key_help: EVIL,
    why: EVIL, moved_from: EVIL, docs_elsewhere: true, verdict: { verdict: 'fail', message: EVIL }, test: { path: EVIL, query: { [EVIL]: EVIL } }, headers: { [EVIL]: EVIL },
    actions: ['read', EVIL].map((access) => ({ name: EVIL, description: EVIL, method: EVIL, path: EVIL, access, params: [{ name: EVIL, in: EVIL, description: EVIL }] })) });
  const evilRow = (state) => row({ state, card: evil, replaces: EVIL }, { name: EVIL, unlocks: EVIL, connected: state === 'ready', account: EVIL, docs_url: 'javascript:alert(1)' });
  for (const state of ['draft', 'ready', 'login', 'needs_key']) {
    s = await show(evilRow(state));
    s.ctrl.removedConnectors = [{ id: EVIL, name: EVIL, host: EVIL }];
    s.ctrl._ccError.cx_order_desk = EVIL;
    s.ctrl.renderModal();
    s.ctrl.openMenu();
    s.ctrl._ccNotice(s.ctrl.model.connectors[0]);
    const all = s.els['cm-explorer-modal'].innerHTML + s.els['cm-popover'].innerHTML + s.added.map((a) => a.innerHTML).join('') +
      keyPage.pageHtml(evilRow(state), { busy: false, error: EVIL });
    check('all agent text is escaped (' + state + ')', all.includes('&lt;img') && !/<img|onerror=alert\(1\)>|javascript:/.test(all.replace(/&lt;img src=x onerror=alert\(1\)&gt;/g, '')) && !/"'/.test(all),
      (all.match(/.{60}<img.{40}/) || [''])[0]);
  }

  // ---- the key ----
  s = await show(row(), (url, opts, st) => {
    if (!url.endsWith('/confirm')) return null;
    st.rows = [row({ state: 'ready', card: card({ verdict: { verdict: 'pass', message: 'It works.' } }) }, { connected: true, enabled: true })];
    return ok({ ok: true, saved: true, verdict: 'pass', message: 'It works.' });
  });
  let f = form('cx_order_desk', 'd1', { key: KEY });
  await s.ctrl.submitKey(f);
  const post = s.calls.find((c) => c.url.endsWith('/confirm'));
  check('the key is sent with the digest of the card on screen', JSON.parse(post.body).key === KEY && JSON.parse(post.body).digest === 'd1');
  check('the field is emptied and the key stays nowhere else',
    f.fields[0].value === '' && !JSON.stringify([s.ctrl.model, s.ctrl._ccError, s.sent, s.calls.filter((c) => c !== post)]).includes(KEY) &&
    !s.els['cm-explorer-modal'].innerHTML.includes(KEY));
  const html = s.els['cm-explorer-modal'].innerHTML;
  check('afterwards: the same switch as every connector, changing things off, verdict shown',
    /data-cm-toggle="cx_order_desk"/.test(html) && /aria-checked="false" data-cc-write="cx_order_desk"/.test(html) && /It works/.test(html));

  s = await show(row(), (url) => (url.endsWith('/confirm') ? no(409, { error: 'This connector changed while you were looking at it.' }) : null));
  const log = [];
  const place = { get scrollTop() { return 400; }, set scrollTop(v) { log.push(v); } };
  s.doc.querySelector = (sel) => (sel === '.cm-drawer-body' ? place : null);
  const drawAll = s.ctrl.renderAll;
  s.ctrl.renderAll = function () { log.push('draw'); return drawAll.call(this); };
  await s.ctrl.submitKey(form('cx_order_desk', 'd1', { key: KEY }));
  check('a refusal is shown on the card', /changed while you were looking/.test(s.els['cm-explorer-modal'].innerHTML));
  check('and the card is drawn from its top, where the refusal is', log.includes(400) && log[log.length - 1] === 'draw', JSON.stringify(log));
  s.ctrl.closeExplorer();
  check('a closed window keeps nothing that was typed', s.els['cm-explorer-modal'].innerHTML === '');

  // Redraw while typing: the value goes back only into the same definition's field
  const withQuery = async (digestAfter) => {
    const rows = [row()];
    const els = { 'cm-explorer-modal': { innerHTML: '', classList: { toggle() {} } } };
    const field = (value) => ({ value, getAttribute: () => 'key', focus() {} });
    const before = field(KEY), after = field('');
    let n = 0;
    const wrap = (el, digest) => ({ getAttribute: (q) => (q === 'data-cc-form' ? 'cx_order_desk' : digest), querySelectorAll: () => [el] });
    const doc = { getElementById: (id) => els[id] || null, querySelector: (sel) => (sel !== '[data-cc-form]' ? null : n++ === 0 ? wrap(before, 'd1') : wrap(after, digestAfter)) };
    const c = lib.createConnectorsMenu({ window: {}, document: doc, fetch: async () => ok({ connectors: rows }) });
    c.modalOpen = true;
    c.renderModal();
    return after.value;
  };
  check('a redraw keeps what the owner is typing', (await withQuery('d1')) === KEY);
  check('NEG: but never moves it to a changed definition', (await withQuery('d2')) === '');

  // ---- may how it connects be offered to others ----
  const WORDS = 'How this app connects may be offered to other users later. Never your key or your data.';
  const BOX = (ticked) => '<label class="cc-row cc-share"><input type="checkbox" data-cc-input="share"' + (ticked ? ' checked' : '') + '><span>' + WORDS + '</span></label>';
  s = await show(row({ share: true }));
  check('the card has the box, ticked, with its words, above the button, once',
    s.html.includes(BOX(true)) && s.html.indexOf(BOX(true)) < s.html.indexOf('type="submit"') && s.html.split(WORDS).length === 2);
  check('the same on the key page', keyPage.pageHtml(row({ share: true }), { minutes: 15 }).includes(BOX(true)));
  check('NEG: without a yes it is not ticked', keyPage.pageHtml(row({}), { minutes: 15 }).includes(BOX(false)));
  check('a no is kept when the page is drawn again', keyPage.pageHtml(row({ share: true }), { minutes: 15, share: false }).includes(BOX(false)));
  for (const ticked of [true, false]) {
    f = form('cx_order_desk', 'd1', { key: KEY, share: 'on' });
    Object.assign(f.fields[1], { type: 'checkbox', checked: ticked });
    const body = require(path.join(ROOT, 'src/ui/connectors/CreateConnector.js')).views.takeForm(f);
    check('the form sends a real boolean: ' + ticked, body.share === ticked && body.key === KEY);
  }
  const posts2 = [], el2 = { innerHTML: '', addEventListener: (n, fn) => { posts2[n] = fn; } };
  keyPage.start({ getElementById: (id) => (id === 'boot' ? { textContent: JSON.stringify({ item: row({ share: true }), token: 't' }), parentNode: { removeChild() {} } } : el2) },
    async () => no(400, { error: 'The key does not look right.' }));
  f = form('cx_order_desk', 'd1', { key: KEY, share: 'on' });
  Object.assign(f.fields[1], { type: 'checkbox', checked: false });
  posts2.submit({ preventDefault() {}, target: f });
  await settle();
  check('a mistyped key does not tick the box again', el2.innerHTML.includes(BOX(false)));
  for (const share of [true, false]) {
    s = await show(row({ state: 'ready', share }, { connected: true, enabled: true }));
    check('a finished connector has the box, as stored: ' + share,
      s.html.includes('<input type="checkbox" data-cc-share="cx_order_desk"' + (share ? ' checked' : '') + '><span>' + WORDS));
    s.ctrl._handleModalClick(click({ 'data-cc-share': 'cx_order_desk' }));
    await settle();
    const sent = s.calls.find((c) => c.url.endsWith('/custom/cx_order_desk/share'));
    check('pressing it saves the other value: ' + !share, sent && sent.method === 'POST' && sent.body === JSON.stringify({ share: !share }), sent && sent.body);
  }

  // ---- with a key page, yes is only said there ----
  const custom = (share, keyPageUrl) => row({ state: 'ready', share, key_page: keyPageUrl, key_page_only: !!keyPageUrl }, { connected: true, enabled: true });
  s = await show(custom(false, PAGE));
  check('with a key page, an unticked box in the app is a link to it, with no box to press',
    s.html.includes('<a class="cc-row cc-share" href="' + PAGE + '" target="_blank" rel="noopener"><span class="cc-box" role="img" aria-label="Not ticked."></span><span>' + WORDS) &&
    !/data-cc-share/.test(s.html));
  s = await show(custom(true, PAGE));
  check('a ticked one can still be unticked from the app', /data-cc-share="cx_order_desk" checked/.test(s.html));
  s = await show(custom(false, ''));
  check('without a key page it stays a box', /data-cc-share="cx_order_desk"/.test(s.html) && !/<a class="cc-row cc-share"/.test(s.html));
  for (const share of [true, false]) {
    const on = [], sent3 = [], el3 = { innerHTML: '', addEventListener: (n, fn) => { on[n] = fn; } };
    keyPage.start({ getElementById: (id) => (id === 'boot' ? { textContent: JSON.stringify({ item: custom(share, PAGE), token: 't' }), parentNode: { removeChild() {} } } : el3) },
      async (url, o) => { sent3.push({ url, o }); return ok({ ok: true, item: custom(!share, PAGE) }); });
    check('on the key page it is a box, both ways: ' + share,
      el3.innerHTML.includes('<input type="checkbox" data-cc-share="cx_order_desk"' + (share ? ' checked' : '') + '>') && !/<a class="cc-row cc-share"/.test(el3.innerHTML));
    on.click(click({ 'data-cc-share': 'cx_order_desk' }));
    await settle();
    check('and pressing it saves the other value there: ' + !share, sent3.length === 1 && sent3[0].url === '/keys/connector/cx_order_desk/share' &&
      sent3[0].o.body === JSON.stringify({ share: !share }) && sent3[0].o.headers['X-JB-Staff-Surface'] === 't', JSON.stringify(sent3));
    check('then the key form follows it: ' + !share, el3.innerHTML.includes('data-cc-input="share"' + (share ? '>' : ' checked>')));
  }

  const on4 = [], el4 = { innerHTML: '', addEventListener: (n, fn) => { on4[n] = fn; } };
  keyPage.start({ getElementById: (id) => (id === 'boot' ? { textContent: JSON.stringify({ item: custom(false, PAGE), token: 't' }), parentNode: { removeChild() {} } } : el4) },
    async () => no(422, { verdict: 'fail', message: 'No.', item: custom(false, PAGE) }));
  f = form('cx_order_desk', 'd1', { key: KEY, share: 'on' });
  Object.assign(f.fields[1], { type: 'checkbox', checked: true });
  on4.submit({ preventDefault() {}, target: f });
  await settle();
  check('a finished connector: after a refused key the form and the box above it say the same',
    el4.innerHTML.includes('data-cc-share="cx_order_desk">') && el4.innerHTML.includes('data-cc-input="share">'), el4.innerHTML.match(/data-cc-(input="share"|share=)[^>]*>/g));

  // ---- the tag ----
  t = setup([row()]);
  check('the tag is recognised', t.ctrl.showConnectorTag('Ready. [CONNECTOR:cx_order_desk]') === true);
  await settle();
  check('no draft opens by itself, there is only a notice',
    !t.ctrl.modalOpen && t.added.some((a) => a.id === 'cc-notice' && /Nothing is connected or changed/.test(a.innerHTML)));
  t.added.find((a) => a.id === 'cc-notice').onclick(click({ 'data-cc-look': '1' }));
  check('and its button opens the card', t.ctrl.modalOpen && t.ctrl.drawerKey === 'connector:cx_order_desk');
  check('NEG: other text is not a tag', !t.ctrl.showConnectorTag('[CONNECTOR:../x]') && !t.ctrl.showConnectorTag('[CONNECTOR:github]') && !t.ctrl.showConnectorTag(''));

  // ---- remove and undo, permissions ----
  s = await show(row({ state: 'ready' }, { connected: true, enabled: true }));
  s.ctrl._handleModalClick(click({ 'data-cc-act': 'remove', 'data-cc-id': 'cx_order_desk' }));
  await settle();
  check('remove goes to the owner route', s.calls.some((c) => c.url.endsWith('/custom/cx_order_desk/remove') && c.method === 'POST'));
  s.ctrl.removedConnectors = [{ id: 'cx_order_desk', name: 'Order Desk', host: 'api.example.com' }];
  s.ctrl.renderModal();
  check('a removed one can be undone', /data-cc-act="restore" data-cc-id="cx_order_desk"/.test(s.els['cm-explorer-modal'].innerHTML));
  s.ctrl._handleModalClick(click({ 'data-cc-write': 'cx_order_desk' }));
  await settle();
  const put = s.calls.find((c) => c.url === '/api/vault/connectors/cx_order_desk/policy');
  check('allowing changes uses the existing policy route', put && put.method === 'PUT' && put.body === '{"allow_write":true,"allow_destructive":true}');

  s = await show(row({ state: 'ready', allow_write: true }, { connected: true, enabled: true }), (url) => (url.endsWith('/enabled') ? ok({ ok: true, enabled: false }) : null));
  await s.ctrl.setConnectorEnabled('cx_order_desk', false);
  check('switched off, the card no longer says it may change things', /aria-checked="false" data-cc-write/.test(s.els['cm-explorer-modal'].innerHTML));

  // ---- wiring and house rules ----
  const js = read('src/ui/connectors/CreateConnector.js') + read('src/ui/connectors/KeyPage.js'), css = read('src/ui/connectors/ConnectorsMenu.css');
  const app = read('src/app.js'), index = read('index.html');
  check('index.html loads CreateConnector.js before ConnectorsMenu.js',
    index.indexOf('connectors/CreateConnector.js') > 0 && index.indexOf('connectors/CreateConnector.js') < index.indexOf('connectors/ConnectorsMenu.js'));
  check('app.js handles the tag on all three reply paths', (app.match(/showConnectorTag\?\.\(/g) || []).length === 3);
  check('app.js takes the tag out of every shown text',
    (app.match(/\.replace\(\/\\\[CONNECTOR:/g) || []).length === (app.match(/\.replace\(\/\\\[CANVAS_URL:/g) || []).length);
  check('signing out of the app also signs out of the key page, before the session is gone',
    /signOut\(\) \{[^}]*keyOrigin;[^\n]*\n[^\n]*fetch\(keys \+ '\/keys\/signout', \{ method: 'POST', mode: 'no-cors', credentials: 'include'[^\n]*\n\s*Clerk\.signOut\(\)/.test(app));
  check('nothing is kept in the browser', !/localStorage|sessionStorage|indexedDB/.test(js));
  check('new controls are at least 44px', /\.cc-create-row,\s*\.cc-row \{\s*min-height: 44px/.test(css) && /\.cc-btn \{\s*min-height: 44px/.test(css) && /\.cc-field input \{\s*min-height: 44px/.test(css));
  check('the tick box row is one of them', /cc-row cc-share/.test(js) && /\.cc-share \{[^}]*box-sizing: border-box/.test(css));

  if (failed) {
    console.log(`\n${failed} check(s) FAILED`);
    process.exit(1);
  }
  console.log('\nall create-connector checks passed');
}

run().catch((err) => {
  console.error(err);
  process.exit(1);
});
