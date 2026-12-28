// connectors-plus-menu.test.js — Chat input '+' popover & Plugin & Connector Explorer
//
//   node tests/js/connectors-plus-menu.test.js
//
// Verifies:
//   1. AppShell + index.html + admin.html + app.js wiring (plus button is type="button",
//      single source of truth endpoints shared with Admin Panel).
//   2. Hygiene negative controls: zero duplicate localStorage/sessionStorage stores,
//      zero external CDN/Google Fonts, brand blue/cyan palette guard (no disallowed hues).
//   3. Pure logic & controller state sync with mocked fetch + DOM (refresh, toggle,
//      connect OAuth, guided setup guard, disconnect, 403 fail-closed, XSS escaping).

const fs = require('fs');
const path = require('path');
const ROOT = path.join(__dirname, '..', '..');
const read = (p) => fs.readFileSync(path.join(ROOT, p), 'utf8');

const lib = require(path.join(ROOT, 'src/ui/connectors/ConnectorsMenu.js'));

let failed = 0;
function check(name, ok, detail) {
  console.log(`${ok ? 'PASS' : 'FAIL'}  ${name}${ok ? '' : '  -> ' + detail}`);
  if (!ok) failed++;
}

async function run() {
  // ---- 1. Static wiring & hygiene checks ----
  const shell = read('src/ui/AppShell.js');
  const indexHtml = read('index.html');
  const appJs = read('src/app.js');
  const adminHtml = read('src/admin.html');
  const menuJs = read('src/ui/connectors/ConnectorsMenu.js');
  const menuCss = read('src/ui/connectors/ConnectorsMenu.css');

  check('AppShell has #tp-plus-btn with type="button"',
    /<button\s+type="button"\s+class="tp-plus-btn"\s+id="tp-plus-btn"/.test(shell),
    'missing #tp-plus-btn type="button"');
  check('AppShell has #tp-active-connectors chips bar',
    /id="tp-active-connectors"/.test(shell), 'missing #tp-active-connectors');
  const layer = (css, sel) => { const m = css.match(new RegExp('^\\s*' + sel + ' \\{[^}]*?z-index:\\s*(\\d+)', 'm')); return m ? Number(m[1]) : -1; };
  const chat = layer(read('src/styles/base.css'), '#transcript-panel'), pop = layer(menuCss, '\\.cm-popover'), win = layer(menuCss, '\\.cm-modal-backdrop'), toast = layer(menuCss, '\\.cm-toast');
  check('the menu, its window and its messages open above the chat panel', chat > 0 && pop > chat && win > pop && toast > win, 'layers: ' + [chat, pop, win, toast]);

  const phone = menuCss.slice(menuCss.indexOf('@media (max-width: 760px)'));
  check('the menu keeps its desktop size on a phone', !/\.cm-popover \{[^}]*(left|right|stretch)/.test(phone) && !/\.cm-tree-panel[^{]*\{[^}]*width/.test(phone), 'the phone rules widen the menu');
  check('connectors come first and the quick actions are one row under them, in one box',
    (menuJs.match(/class="cm-tree-panel"/g) || []).length === 1 && !/class="cm-panel"|toggle-tree/.test(menuJs) &&
    menuJs.indexOf('class="cm-tree-scroll"') < menuJs.indexOf('class="cm-quick-row"') &&
    ['upload', 'toggle-mode', 'toggle-canvas'].every((a) => menuJs.includes("quick('" + a + "'")), 'the menu is not one box with connectors first');

  check('index.html loads ConnectorsMenu.css and ConnectorsMenu.js',
    indexHtml.includes('src/ui/connectors/ConnectorsMenu.css') &&
    indexHtml.includes('src/ui/connectors/ConnectorsMenu.js'),
    'missing stylesheet or script in index.html');
  check('app.js initializes ConnectorsMenu after TranscriptPanel',
    appJs.includes('window.ConnectorsMenu?.init()'), 'missing init call in app.js');
  check('admin.html uses the same /api/vault/connectors/<id>/enabled toggle endpoint',
    adminHtml.includes("'/api/vault/connectors/'+encodeURIComponent(id)+'/enabled'"),
    'admin.html missing shared enabled toggle endpoint');

  // Negative controls: single source of truth & visual hygiene
  check('NEG: ConnectorsMenu.js has zero localStorage/sessionStorage/indexedDB duplicate stores',
    !/localStorage|sessionStorage|indexedDB/.test(menuJs),
    'client-side duplicate store detected in ConnectorsMenu.js');
  check('NEG: ConnectorsMenu CSS/JS have zero external CDN or Google Fonts URLs',
    !/fonts\.googleapis|fonts\.gstatic|cdn\.jsdelivr|unpkg\.com|cdnjs\.cloudflare|@import\s+url/.test(menuCss + '\n' + menuJs),
    'external CDN or font import detected');
  const bannedHueRe = new RegExp(['pur' + 'ple', 'vio' + 'let', 'ind' + 'igo', '#6d4c' + '9f', '#9d7c' + 'd8', '#a855' + 'f7', '#8b5c' + 'f6'].join('|'), 'i');
  check('NEG: ConnectorsMenu CSS/JS keep strict brand blue/cyan palette (zero disallowed hues)',
    !bannedHueRe.test(menuCss + '\n' + menuJs),
    'disallowed hue token detected');

  // ---- 2. Pure transform & security checks ----
  check('safeExternalUrl allows https and rejects javascript:/http:/data:',
    lib.safeExternalUrl('https://docs.github.com/apps') === 'https://docs.github.com/apps' &&
    lib.safeExternalUrl('javascript:alert(1)') === '' &&
    lib.safeExternalUrl('http://insecure.example') === '' &&
    lib.safeExternalUrl('data:text/html,hi') === '',
    'safeExternalUrl validation failed');

  check('escapeHtml neutralizes HTML/script injection characters',
    lib.escapeHtml('<img src=x onerror="alert(1)">') === '&lt;img src=x onerror=&quot;alert(1)&quot;&gt;',
    'escapeHtml mismatch');

  const model = lib.buildExplorerModel(
    [
      { id: 'github', name: 'GitHub', connected: true, enabled: true, platform_configured: true, category: 'Developer & Apps', scopes: ['repo'] },
      { id: 'quickbooks', name: 'QuickBooks', connected: true, enabled: false, platform_configured: true, category: 'Accounting & Trades', scopes: ['accounting'] },
      { id: 'netlify_connect', name: 'Netlify', connected: false, enabled: false, platform_configured: false, category: 'Developer & Apps' }
    ],
    [{ id: 'face-pack', name: 'Face Pack', version: '1.2', type: 'face', status: 'active', description: 'Animated face' }],
    [
      { id: 'face-pack', name: 'Face Pack Duplicate', version: '1.2', type: 'face' },
      { id: 'booking', name: 'Booking', version: '1.0', type: 'tool', description: 'Calendar booking' }
    ]
  );

  check('buildExplorerModel deduplicates installed plugins from available list',
    model.plugins.length === 2 && model.plugins.filter((p) => p.id === 'face-pack').length === 1,
    `got ${model.plugins.length} plugins`);
  check('buildExplorerModel classifies connected / guided statuses accurately',
    model.connectors[0].status === 'connected' &&
    model.connectors[1].enabled === false &&
    model.connectors[2].status === 'guided',
    'status classification mismatch');
  check('filterExplorerItems filters Connected category accurately',
    lib.filterExplorerItems(model, 'Connected', '').map((x) => x.id).join(',') === 'github,quickbooks,face-pack',
    'Connected filter mismatch');
  check('filterExplorerItems searches across scopes and descriptions',
    lib.filterExplorerItems(model, 'All', 'accounting').map((x) => x.id).join(',') === 'quickbooks' &&
    lib.filterExplorerItems(model, 'All', 'booking').map((x) => x.id).join(',') === 'booking',
    'search filter mismatch');
  check('groupConnectorsTree includes dynamic categories plus Plugins',
    lib.groupConnectorsTree(model).map((g) => g.name).join(',') === 'Developer & Apps,Accounting & Trades,Plugins',
    'tree grouping mismatch');

  // ---- 3. Controller end-to-end API sync tests (mocked fetch + window) ----
  const calls = [];
  const serverState = {
    github: { id: 'github', name: 'GitHub', connected: true, enabled: true, platform_configured: true, category: 'Developer & Apps', account: 'builder' },
    netlify_connect: { id: 'netlify_connect', name: 'Netlify', connected: false, enabled: false, platform_configured: false, category: 'Developer & Apps' },
    supabase_connect: { id: 'supabase_connect', name: 'Supabase', connected: false, enabled: false, platform_configured: true, category: 'Developer & Apps' }
  };

  async function mockFetch(url, opts) {
    calls.push({ url, method: (opts && opts.method) || 'GET', headers: (opts && opts.headers) || {}, body: opts && opts.body });
    if (url === '/api/vault/connectors') {
      return { ok: true, status: 200, json: async () => ({ connectors: Object.values(serverState), relay_origin: 'https://relay.example.com' }) };
    }
    if (url === '/api/plugins') {
      return { ok: true, status: 200, json: async () => ({ plugins: [{ id: 'p1', name: 'Demo Plugin', status: 'active' }] }) };
    }
    if (url === '/api/plugins/available') {
      return { ok: true, status: 200, json: async () => ({ plugins: [] }) };
    }
    if (url === '/api/vault/connectors/github/enabled' && opts && opts.method === 'PUT') {
      const parsed = JSON.parse(opts.body);
      serverState.github.enabled = Boolean(parsed.enabled);
      return { ok: true, status: 200, json: async () => ({ ok: true, id: 'github', connected: true, enabled: serverState.github.enabled }) };
    }
    if (url === '/api/vault/oauth/supabase_connect/connect') {
      return { ok: true, status: 200, json: async () => ({ url: 'https://api.supabase.com/v1/oauth/authorize?state=demo' }) };
    }
    if (url === '/api/vault/oauth/github/disconnect' && opts && opts.method === 'POST') {
      serverState.github.connected = false;
      serverState.github.enabled = false;
      return { ok: true, status: 200, json: async () => ({ ok: true }) };
    }
    return { ok: false, status: 404, json: async () => ({ ok: false, error: 'not found' }) };
  }

  let openedPopup = null;
  const fakeWin = {
    location: { origin: 'https://demo.example.com', href: '' },
    innerHeight: 800,
    innerWidth: 1200,
    confirm: () => true,
    open: () => { openedPopup = { closed: false, location: { href: '' }, close() { this.closed = true; } }; return openedPopup; },
    addEventListener: () => {}
  };

  const ctrl = lib.createConnectorsMenu({
    window: fakeWin,
    document: null,
    fetch: mockFetch,
    getToken: async () => 'jwt-demo-token'
  });

  await ctrl.refresh({ silent: true });
  check('refresh() sends Bearer token to /api/vault/connectors and /api/plugins',
    calls.some((c) => c.url === '/api/vault/connectors' && c.headers.Authorization === 'Bearer jwt-demo-token') &&
    ctrl.model.connectors.length === 3 &&
    ctrl.model.plugins.length === 1,
    'refresh sync failed');

  const toggled = await ctrl.setConnectorEnabled('github', false);
  check('setConnectorEnabled() calls PUT /api/vault/connectors/github/enabled and updates model',
    toggled === true &&
    serverState.github.enabled === false &&
    ctrl.model.connectors.find((c) => c.id === 'github').enabled === false,
    'toggle sync failed');

  // The list in the menu: a connected app stands at the top with its switch, and only there
  const body = ctrl._renderTreeBody(ctrl.model.connectors.filter((c) => c.connected));
  const times = (text) => body.split(text).length - 1;
  check('a connected app is listed once, an unconnected one stays under its category',
    times('data-cm-toggle="github"') === 1 && times('data-cm-connect="supabase_connect"') === 1 && !/data-cm-connect="github"/.test(body),
    'github ' + times('data-cm-toggle="github"') + ', supabase ' + times('data-cm-connect="supabase_connect"'));

  // Guided setup negative control: unconfigured connector does NOT hit /connect
  const guidedRes = await ctrl.connectOAuth('netlify_connect');
  check('NEG: unconfigured connector opens Explorer detail drawer instead of hitting /connect',
    guidedRes === false &&
    ctrl.modalOpen === true &&
    ctrl.drawerKey === 'connector:netlify_connect' &&
    !calls.some((c) => c.url.includes('netlify_connect/connect')),
    'unconfigured connector attempted OAuth connect');

  // Configured connector launches OAuth popup via /api/vault/oauth/<id>/connect
  const oauthRes = await ctrl.connectOAuth('supabase_connect');
  check('configured connector opens popup and redirects to /api/vault/oauth/supabase_connect/connect URL',
    oauthRes === true &&
    openedPopup &&
    openedPopup.location.href === 'https://api.supabase.com/v1/oauth/authorize?state=demo',
    'OAuth popup flow failed');
  ctrl.cancelPendingOAuth();

  const discRes = await ctrl.disconnectOAuth('github');
  check('disconnectOAuth() calls POST /api/vault/oauth/github/disconnect and refreshes state',
    discRes === true &&
    ctrl.model.connectors.find((c) => c.id === 'github').connected === false &&
    ctrl.model.connectors.find((c) => c.id === 'github').enabled === false,
    'disconnect flow failed');

  // 403 fail-closed negative control (non-admin user)
  const nonAdminCtrl = lib.createConnectorsMenu({
    window: fakeWin,
    document: null,
    fetch: async () => ({ ok: false, status: 403, json: async () => ({ error: 'admin_required' }) })
  });
  await nonAdminCtrl.refresh({ silent: true });
  check('NEG: 403 admin_required sets authDenied=true with zero fake connectors',
    nonAdminCtrl.authDenied === true && nonAdminCtrl.model.connectors.length === 0,
    '403 handling failed');

  const admin = read('src/admin.html');
  check('the owner\'s admin page does not send anybody to the operator\'s page',
    /id="nav-platform-setup" style="display:none"/.test(admin) && (admin.match(/show\(\\?'platform-setup\\?'\)/g) || []).length === 1 &&
    /if\(d\.operator\) \$\('nav-platform-setup'\)\.style\.display='';/.test(admin) && !/operator-level|routes\/vault\.py/.test(admin.slice(0, admin.indexOf('<script>'))) &&
    !/Not enabled by platform|platform admin has not|b\.error\|\|'Platform OAuth/.test(admin), 'an operator text is back');

  // ---- 4. Shown only where it works: each state of an account ----
  const TECH = /Platform OAuth|Platform Setup|Operator|OAuth|via relay|\/api\/|platform-setup|vault/i;
  async function menuFor(answer) {
    const box = {};
    const el = (id) => (box[id] = box[id] || { id, innerHTML: '', style: { setProperty() {} }, classList: { toggle() {} }, setAttribute() {},
      addEventListener() {}, getBoundingClientRect: () => ({ top: 500, left: 10 }), querySelector: () => null });
    const d = { getElementById: (id) => (/^(cm-popover|tp-plus-btn|cm-explorer-modal)$/.test(id) ? el(id) : null), querySelector: () => null };
    const c = lib.createConnectorsMenu({ window: fakeWin, document: d, getToken: async () => 'jwt', fetch: async (url) => {
      if (url !== '/api/vault/connectors') return { ok: true, status: 200, json: async () => ({ plugins: [] }) };
      if (answer && answer.answer) { const now = answer.answer; return typeof now === 'number' ? { ok: false, status: now, json: async () => ({}) } : { ok: true, status: 200, json: async () => now }; }
      return typeof answer === 'number' ? { ok: false, status: answer, json: async () => ({}) } : { ok: true, status: 200, json: async () => answer };
    } });
    c.openMenu();
    const before = box['cm-popover'].innerHTML;            // the list is still on its way
    for (let i = 0; i < 100 && (c.loading || i < 3); i++) await new Promise((go) => setTimeout(go, 5));
    if (c.loading || (typeof answer !== 'number' && !answer.answer && !c.loaded)) throw new Error('the list never arrived');
    const menu = box['cm-popover'].innerHTML;
    let rest = '';
    for (const item of c.model.connectors) { c.openExplorer('All', 'connector:' + item.id); c.drawerKey = 'connector:' + item.id; c.renderModal(); rest += box['cm-explorer-modal'].innerHTML; }
    return { before, menu, rest, all: before + menu + rest, c, box };
  }
  const svc = (id, over) => Object.assign({ id, name: id, connected: false, enabled: false, platform_configured: true, category: 'Developer & Apps' }, over);
  // the Connectors part is always there; with nothing behind it, it offers nothing to press
  const noOffer = (h, says) => /cm-quick-row/.test(h) && (h.match(/cm-quick-btn/g) || []).length === 3 && /cm-tree-title">Connectors</.test(h) &&
    says.test(h) && !/See all|Create a connector|cm-leaf|data-cm-(connect|detail|find)/.test(h);
  const NOTHING = /Nothing can be connected here yet\./, SIGN_IN = /Sign in as the owner/, NOT_LOADED = /could not be loaded|Loading\.\.\./;
  let m = await menuFor({ connectors: [], can_create: false, test_view: false });
  check('nothing usable: the part says so and offers nothing', noOffer(m.menu, NOTHING) && noOffer(m.before, NOT_LOADED), m.menu);
  for (const [code, says] of [[401, SIGN_IN], [403, SIGN_IN], [500, NOT_LOADED]]) {
    const h = (await menuFor(code)).menu;
    check('list refused or failed (' + code + '): the part says why and offers nothing', noOffer(h, says), h);
  }
  m = await menuFor({ connectors: [] });
  check('a server that does not say it can: nothing to create is offered', noOffer(m.menu, NOTHING), m.menu);

  // logins and keys the owner types in themselves
  const login = (over) => Object.assign({ id: 'agencyzoom', name: 'AgencyZoom', type: 'multi_field', saved: false, complete: false, used: false, verdict: '', pending: '',
    fields: [{ id: 'username', name: 'AgencyZoom email', secret: false }, { id: 'password', name: 'AgencyZoom password', secret: true }] }, over);
  const cal = login({ id: 'booking', name: 'Cal.com', type: 'api_key', used: true, fields: [] });
  m = await menuFor({ connectors: [], logins: [login(), cal], can_create: false });
  check('empty account: what can be added is listed and each row opens a form', /Logins and keys/.test(m.menu) &&
    /data-cm-detail="login:agencyzoom"/.test(m.menu) && /data-cm-detail="login:booking"/.test(m.menu) && /Not added yet/.test(m.menu) &&
    !/Connected|Nothing can be connected/.test(m.menu), m.menu);
  m = await menuFor({ connectors: [], logins: [login({ saved: true, complete: true, used: true }), cal], can_create: false });
  check('one saved login: "Saved", never "Connected"', /Change AgencyZoom/.test(m.menu) && />Saved</.test(m.menu) && !/>Connected|· Connected/.test(m.menu), m.menu);
  const lines = [[{ saved: true, complete: true, used: true, verdict: 'pass' }, 'Saved · tested and working'],
    [{ saved: true, complete: true, used: true, verdict: 'fail' }, 'Saved · rejected by the provider'],
    [{ saved: true, complete: true }, 'Saved · nothing uses it yet'],
    [{ saved: true, used: true }, 'Partly filled in'],
    [{ saved: true, complete: true, used: true, pending: 'Saved. It is not active yet.' }, 'Saved · not active yet']];
  check('what a row says is only what is known', lines.every(([over, text]) => lib.loginStatus(login(over)) === text), lines.map(([o]) => lib.loginStatus(login(o))).join(' | '));

  // saving goes to the vault route and nowhere else
  const sent = [];
  const form = (await menuFor({ connectors: [], logins: [login(), cal] })).c;
  form._api = async (url, o) => { if (o && o.method === 'PUT') sent.push([url, JSON.parse(o.body)]); return { ok: true, status: 200, json: async () => ({ ok: true, connectors: [], logins: [] }) }; };
  const formOf = (id, values) => { const inputs = Object.entries(values).map(([k, v]) => ({ value: v, getAttribute: () => k }));
    return { inputs, getAttribute: () => id, querySelectorAll: () => inputs }; };
  const half = formOf('agencyzoom', { username: 'someone@example.org', password: '' });
  check('a new login with a field missing is not sent', await form.saveLogin(half) === false && sent.length === 0 && half.inputs[0].value === 'someone@example.org', JSON.stringify(sent));
  const full = formOf('agencyzoom', { username: 'someone@example.org', password: 'not-a-real-one' });
  await form.saveLogin(full);
  check('a login is saved through the vault route, and the fields are emptied', sent.length === 1 && sent[0][0] === '/api/vault/credentials/agencyzoom' &&
    JSON.stringify(sent[0][1]) === JSON.stringify({ fields: { username: 'someone@example.org', password: 'not-a-real-one' } }) &&
    full.inputs.every((i) => i.value === ''), JSON.stringify(sent));
  // removing what was saved: asked in the form itself, then the same vault route
  const mine = login({ saved: true, complete: true, used: true, removable: true });
  const rm = (await menuFor({ connectors: [], logins: [mine, cal] })).c;
  const drawn = (id) => { rm.drawerKey = 'login:' + id; return rm._renderDetailDrawer(); };
  check('a saved login has a Remove button, an unsaved one none', /data-cm-remove=/.test(drawn('agencyzoom')) && !/data-cm-remove/.test(drawn('booking')), drawn('agencyzoom'));
  rm.model.logins[0].removable = false;
  const notTheirs = drawn('agencyzoom');
  rm.model.logins[0].removable = true;
  check('NEG: what the owner did not save has no Remove button, unlike their own', !/data-cm-remove/.test(notTheirs) && /data-cm-remove=/.test(drawn('agencyzoom')), notTheirs);
  rm._removeAsk = 'agencyzoom';
  const asked = drawn('agencyzoom');
  check('the question names the login, with yes and keep', /Remove the AgencyZoom login\? Your agent can no longer use it\./.test(asked) &&
    />Yes, remove</.test(asked) && />Keep it</.test(asked), asked);
  const rmCalls = [];
  rm._api = async (url, o) => { rmCalls.push([(o && o.method) || 'GET', url]); return { ok: true, status: 200, json: async () => ({ ok: true, removed: true, message: 'Removed.', connectors: [], logins: [login()] }) }; };
  const gone = typeof rm.removeLogin === 'function' && await rm.removeLogin('agencyzoom');
  check('yes removes through the vault route', gone === true && rmCalls.some(([v, u]) => v === 'DELETE' && u === '/api/vault/credentials/agencyzoom'), JSON.stringify(rmCalls));
  check('and the form says not added', /Not added yet/.test(drawn('agencyzoom')) && !/data-cm-remove/.test(drawn('agencyzoom')), drawn('agencyzoom'));

  const note = 'Removed from your saved logins. Your agent stops having it once the server has taken it out; we are told.';
  m = await menuFor({ connectors: [], logins: [login({ leaving: note })] });
  m.c.drawerKey = 'login:agencyzoom';
  check('a removal the server has still to finish: not added, with the note on the row and the form', /Not added yet/.test(m.menu) &&
    m.menu.includes(note) && m.c._renderDetailDrawer().includes(note) && !/data-cm-remove/.test(m.c._renderDetailDrawer()), m.menu);

  m = await menuFor({ connectors: [], can_create: true });
  check('a vault key: the connector part with the button to create one', /Create a connector/.test(m.menu) && /Nothing connected yet/.test(m.menu) && !TECH.test(m.all), m.menu);
  m = await menuFor({ connectors: [svc('github')], can_create: false });
  check('a sign-in service without a vault key: that service, no button to create one',
    /data-cm-connect="github"/.test(m.menu) && !/Create a connector|data-cc-create/.test(m.all) && !TECH.test(m.all), (m.all.match(TECH) || [m.menu])[0]);
  m = await menuFor({ connectors: [svc('github', { connected: true, enabled: true, platform_configured: false, scopes: ['repo'] })], can_create: false });
  check('a connected service keeps its switch', /data-cm-toggle="github"/.test(m.menu) && !TECH.test(m.all), (m.all.match(TECH) || [m.menu])[0]);
  // the page stays open: what changed in between has to show the next time the menu opens
  const settle = async (c) => { for (let i = 0; i < 100 && (c.loading || i < 3); i++) await new Promise((go) => setTimeout(go, 5)); };
  const live = { answer: 401 };
  m = await menuFor(live);
  check('a refused list offers nothing', noOffer(m.menu, SIGN_IN), m.menu);
  live.answer = { connectors: [], can_create: true };
  m.c.closeMenu(); m.c.openMenu(); await settle(m.c);
  check('a key that arrived later shows without reloading the page', /Create a connector/.test(m.box['cm-popover'].innerHTML), m.box['cm-popover'].innerHTML);
  live.answer = 500;
  m.c.closeMenu(); m.c.openMenu(); await settle(m.c);
  check('a failed reload keeps the last list', /Create a connector/.test(m.box['cm-popover'].innerHTML), m.box['cm-popover'].innerHTML);

  // a switch flipped while the list is on its way: the older answer must not flip it back
  let release; const gate = new Promise((go) => { release = go; }); let reads = 0, on = true;
  const race = lib.createConnectorsMenu({ window: fakeWin, document: null, getToken: async () => 'jwt', fetch: async (url, o) => {
    if (o && o.method === 'PUT') { on = false; return { ok: true, status: 200, json: async () => ({ ok: true, enabled: false }) }; }
    if (url !== '/api/vault/connectors') return { ok: true, status: 200, json: async () => ({ plugins: [] }) };
    const was = on; if (++reads === 2) await gate;
    return { ok: true, status: 200, json: async () => ({ connectors: [svc('github', { connected: true, enabled: was })] }) };
  } });
  await race.refresh({ silent: true });
  const slowRead = race.refresh({ silent: true });
  await new Promise((go) => setTimeout(go, 5));
  await race.setConnectorEnabled('github', false); release(); await slowRead;
  check('an older list does not undo a switch', race.model.connectors[0].enabled === false && reads === 3, `reads ${reads}`);

  // the owner's admin page, run for real: its Connectors object with a page made of plain objects
  const cxSrc = admin.slice(admin.indexOf('const Connectors={'), admin.indexOf('\n};', admin.indexOf('const Connectors={')) + 3);
  const page = {};
  const $ = (id) => (page[id] = page[id] || { innerHTML: '', style: {} });
  const Cx = new Function('$', 'esc', 'CX_ICONS', 'CX_ICON_BY_ID', cxSrc + ';return Connectors')($, String, {}, {});
  const adminFor = (data) => { Cx.data = data; Cx.render(); return { text: page['connectors-content'].innerHTML, intro: page['cx-intro'].style.display !== 'none' }; };
  let a = adminFor({ connectors: [], can_create: false });
  check('admin page, nothing usable: one plain sentence and no "Press Connect"', /No app here connects in one click yet/.test(a.text) && !a.intro && !/server/.test(a.text), a.text);
  a = adminFor({ connectors: [], can_create: true });
  check('admin page, only own connectors possible: it says where', /Create a connector/.test(a.text) && !a.intro && !/nothing to connect/.test(a.text), a.text);
  a = adminFor({ connectors: [svc('github')], can_create: false });
  check('admin page, a sign-in service: the card and how it works', /cx-card-github/.test(a.text) && a.intro && !/Create a connector|Test view/.test(a.text), a.text);
  a = adminFor({ connectors: [svc('netlify_connect', { platform_configured: false })], can_create: false, test_view: true });
  check('admin page, test view: marked as a test', /Test view: clients do not see/.test(a.text), a.text);

  m = await menuFor({ connectors: [svc('netlify_connect', { platform_configured: false })], can_create: false, test_view: true });
  check('the window with all connectors is marked as a test as well', /Test view: clients do not see/.test(m.rest), 'no mark');
  check('the test view is marked as a test', /Test view: clients do not see/.test(m.menu) && /Create a connector/.test(m.menu) && /Not ready yet/.test(m.all) && !TECH.test(m.all),
    (m.all.match(TECH) || [m.menu])[0]);

  // ---- 5. Connections an account already has: only a real check makes them "Connected" ----
  const at = (min) => new Date(Date.now() - min * 60000).toISOString();
  const own = (live, over) => svc('live_field_app', Object.assign({ name: 'Field App', connected: live.state === 'connected', enabled: true, live }, over));
  const says = lib.liveStatus;
  check('a check says when it was', says({ state: 'connected', checked_at: at(2.5) }) === 'Connected · checked 2 min ago' &&
    says({ state: 'connected', checked_at: at(0.2) }) === 'Connected · checked just now' && says({ state: 'connected', checked_at: at(200), managed_by: 'JamBot' }) === 'Connected · managed by JamBot · checked 3 h ago',
    says({ state: 'connected', checked_at: at(2.5) }));
  check('NEG: never "Connected" without the time of a check, or after a failed one', !/^Connected/.test(says({ state: 'connected', checked_at: '' })) &&
    !/^Connected/.test(says({ state: 'connected', checked_at: 'yesterday' })) && says({ state: 'unknown', checked_at: at(130) }) === 'We could not check this just now · last worked 2 h ago', says({ state: 'connected', checked_at: '' }));
  m = await menuFor({ connectors: [own({ state: 'connected', checked_at: at(3) })], can_create: false });
  check('a connection made elsewhere shows as connected, also where nothing can be created', /cm-section-label">Connected</.test(m.menu) && /Field App/.test(m.menu) && /checked 3 min ago/.test(m.menu) && !TECH.test(m.all), m.menu);
  check('it has no switch, no connect and no disconnect', !/data-cm-(toggle|connect|disconnect|check-status|pause)=/.test(m.menu + m.rest), m.rest);
  m = await menuFor({ connectors: [own({ state: 'unknown', checked_at: at(90) })], can_create: false });
  check('NEG: could not be checked: not under "Connected", and it says so', !/cm-section-label">Connected</.test(m.menu) && /We could not check this just now/.test(m.menu) && /0 connected/.test(m.menu) && !/cm-card connected/.test(m.rest), m.menu);
  m = await menuFor({ connectors: [own({ state: 'unknown', checked_at: at(90) }, { connected: true })], can_create: false });
  check('NEG: a "connected" beside a failed check does not count', /0 connected/.test(m.menu), m.menu);
  const slow = { answer: { connectors: [own({ state: 'checking', checked_at: '' })], can_create: false, live_checking: true } };
  m = await menuFor(slow);
  check('while it is checked it says so', /Checking now/.test(m.menu) && Boolean(m.c._checkTimer), m.menu);
  m.c.closeMenu(); clearTimeout(m.c._checkTimer);
  slow.answer = { connectors: [own({ state: 'connected', checked_at: at(0) })], can_create: false };
  m.c.openMenu(); await settle(m.c);
  check('and shows the result when it is there', /Connected · checked just now/.test(m.box['cm-popover'].innerHTML), m.box['cm-popover'].innerHTML);
  check('a device clock that is behind does not turn a good check into a failed one', says({ state: 'connected', checked_at: at(-30) }) === 'Connected · checked just now', says({ state: 'connected', checked_at: at(-30) }));
  m = await menuFor({ connectors: [], can_create: false, live_checking: true });
  check('an answer that is on its way is fetched, also with an empty list', Boolean(m.c._checkTimer), 'no second look');
  let looks = 0; while (m.c._checkTimer && looks < 20) { clearTimeout(m.c._checkTimer); m.c._checkTimer = null; looks++; await m.c.refresh({ silent: true }); }
  check('but not for ever', looks === 8, `${looks} looks`); m.c.closeMenu();
  const bar = { innerHTML: '', style: {} };
  const chips = lib.createConnectorsMenu({ window: fakeWin, document: { getElementById: (id) => (id === 'tp-active-connectors' ? bar : null), querySelector: () => null }, getToken: async () => 'jwt', fetch: async () => ({ ok: false }) });
  chips.model = lib.buildExplorerModel([svc('github', { connected: true, enabled: true }), own({ state: 'connected', checked_at: at(1) })], [], []);
  chips.renderActiveChips();
  check('no pause chip for a connection made elsewhere', /data-cm-pause="github"/.test(bar.innerHTML) && !/Field App/.test(bar.innerHTML), bar.innerHTML);
  m = await menuFor({ connectors: [own({ state: 'connected', checked_at: at(1), managed_by: '<b>x</b>' }, { name: '<img src=x>' })], can_create: false });
  check('names are text, never markup', !/<img src=x>|<b>x<\/b>/.test(m.all), 'markup got through');

  a = adminFor({ connectors: [own({ state: 'connected', checked_at: at(3), managed_by: 'JamBot' })], can_create: false });
  check('admin page: an existing connection with the time of its check, no buttons', /cx-pill on">Connected</.test(a.text) && /Checked /.test(a.text) && /Managed by JamBot/.test(a.text) && !/<button/.test(a.text) && !a.intro, a.text);
  a = adminFor({ connectors: [own({ state: 'unknown', checked_at: at(90) }, { connected: true })], can_create: false });
  check('NEG: admin page: a failed check is not "Connected"', !/cx-pill on|cx-on/.test(a.text) && /could not check this just now/.test(a.text), a.text);

  // ---- 6. The window says what is going on, in plain words ----
  const winFor = async (list) => {
    const seen = {}; const node = (id) => (seen[id] = seen[id] || { innerHTML: '', style: { setProperty() {} }, classList: { toggle() {} }, setAttribute() {}, addEventListener() {}, querySelector: () => null });
    const asked = [];
    const w = lib.createConnectorsMenu({ window: fakeWin, document: { getElementById: (id) => (id === 'cm-explorer-modal' ? node(id) : null), querySelector: () => null }, getToken: async () => 'jwt',
      fetch: async (url) => { asked.push(url); return url === '/api/vault/connectors' ? list() : { ok: true, status: 200, json: async () => ({ plugins: [] }) }; } });
    w.modalOpen = true; w.renderModal(); const first = seen['cm-explorer-modal'].innerHTML;
    await w.refresh({ silent: true });
    return { first, then: seen['cm-explorer-modal'].innerHTML, asked, w, seen };
  };
  const okList = () => ({ ok: true, status: 200, json: async () => ({ connectors: [svc('github')] }) });
  let x = await winFor(okList);
  check('the window says it is loading, then shows the list', /Loading\.\.\./.test(x.first) && !/No connectors/.test(x.first) && /github/.test(x.then), x.first);
  check('the menu does not ask for the catalogue of plugins', !x.asked.some((u) => /plugins\/available/.test(u)), x.asked.join(' '));
  for (const [what, bad] of [['an error', () => ({ ok: false, status: 500, json: async () => ({}) })], ['no network', () => { throw new Error('Failed to fetch'); }], ['a page instead of data', () => ({ ok: true, status: 200, json: async () => JSON.parse('<html>') })]]) {
    x = await winFor(bad);
    check('the window after ' + what + ': one plain sentence', /could not be loaded just now/.test(x.then) && !/No connectors|token|fetch|\(500\)/.test(x.then), x.then.slice(0, 1500));
  }

  if (failed) {
    console.log(`\n${failed} check(s) FAILED`);
    process.exit(1);
  }
  console.log('\nall connectors-plus-menu checks passed');
}

run().catch((err) => {
  console.error(err);
  process.exit(1);
});
