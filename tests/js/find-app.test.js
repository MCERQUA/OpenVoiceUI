// find-app.test.js: "Search 360 apps" in the connectors menu
//
//   node tests/js/find-app.test.js
//
// The list may only say what an app could do and how to get there: it is escaped, it never says
// "connected", it is loaded only when the search is opened, and it keeps nothing in the browser.

const fs = require('fs');
const path = require('path');
const ROOT = path.join(__dirname, '..', '..');
const read = (p) => fs.readFileSync(path.join(ROOT, p), 'utf8');
const lib = require(path.join(ROOT, 'src/ui/connectors/ConnectorsMenu.js'));
const finder = require(path.join(ROOT, 'src/ui/connectors/FindApp.js'));
const views = require(path.join(ROOT, 'src/ui/connectors/CreateConnector.js')).views;
const directory = JSON.parse(read('config/app-directory.json'));

let failed = 0;
function check(name, ok, detail) {
  console.log(`${ok ? 'PASS' : 'FAIL'}  ${name}${ok ? '' : '  -> ' + (detail || '')}`);
  if (!ok) failed++;
}

const index = finder.indexOf(directory);
const names = (q) => finder.search(index, q).map((a) => a.name);
const app = (name) => directory.apps.find((a) => a.name === name);
const EVIL = '<img src=x onerror=alert(1)>"\'';

function setup(connectors, options) {
  const o = options || {};
  const calls = [];
  const sent = [];
  const els = {};
  const element = (id) => ({
    id, style: { setProperty() {} }, innerHTML: '', className: '', value: '', scrollTop: 0, classList: { toggle() {} },
    setAttribute() {}, getAttribute() { return null; }, addEventListener() {}, focus() { this.focused = true; }
  });
  for (const id of ['cm-popover', 'tp-plus-btn', 'cm-explorer-modal']) els[id] = element(id);
  els['tp-plus-btn'].getBoundingClientRect = () => ({ top: 500, left: 10 });
  const doc = {
    getElementById: (id) => els[id] || null, querySelector: () => null, createElement: () => element(''),
    body: {
      appendChild: (el) => {
        el.parentNode = { removeChild() {} };
        els[el.id] = el;
        if (el.id === 'cm-finder') { els['cm-find-input'] = element('cm-find-input'); els['cm-finder-body'] = element('cm-finder-body'); }
      }
    }
  };
  const win = {
    innerHeight: 800, innerWidth: 1200, confirm: () => true,
    ModeManager: { clawdbotMode: { sendMessage: (text) => sent.push(text) } }
  };
  const ok = (body) => ({ ok: true, status: 200, json: async () => body });
  const fetch = async (url, opts) => {
    calls.push({ url, method: (opts && opts.method) || 'GET', headers: opts && opts.headers, body: opts && opts.body });
    if (o.answer) { const special = o.answer(url, opts); if (special) return special; }
    if (url === '/api/vault/connectors') return ok({ connectors: connectors || [], removed: [], logins: o.logins || [], can_create: o.canCreate !== false, test_view: o.testView === true });
    if (url.startsWith('/api/plugins')) return ok({ plugins: [] });
    if (url === '/api/vault/apps') return ok(Object.assign({ wished: [] }, o.directory || directory));
    return ok({ ok: true, id: 'cx_stripe' });
  };
  const ctrl = lib.createConnectorsMenu({ window: win, document: doc, fetch, getToken: async () => 'session' });
  return { ctrl, calls, sent, els, doc };
}
const click = (attrs) => ({ stopPropagation() {}, preventDefault() {}, target: { closest: (sel) => {
  const name = sel.slice(1, -1);
  return name in attrs ? { getAttribute: (n) => attrs[n] } : null;
} } });
const settle = () => new Promise((go) => setTimeout(go, 30));
const body = (t) => t.els['cm-finder-body'].innerHTML;
async function open(connectors, options) {
  const t = setup(connectors, options);
  await t.ctrl.refresh({ silent: true });
  t.ctrl.openFinder();
  await settle();
  return t;
}

async function run() {
  // ---- finding ----
  check('there are at least as many apps as the field promises', directory.apps.length >= 360, String(directory.apps.length));
  check('by name', names('jobber')[0] === 'Jobber', names('jobber').join());
  check('by the beginning of a name', names('quick')[0] === 'QuickBooks', names('quick').join());
  check('by another common name', names('twitter')[0] === 'X (Twitter)' && names('google my business')[0] === 'Google Business Profile' && names('hcp')[0] === 'Housecall Pro',
    [names('twitter')[0], names('google my business')[0], names('hcp')[0]].join());
  check('a letter wrong', names('jobbr')[0] === 'Jobber', names('jobbr').join());
  check('letters swapped', names('stirpe')[0] === 'Stripe', names('stirpe').join());
  check('letters left out of a longer name', names('housecal pro')[0] === 'Housecall Pro' && names('compnycam')[0] === 'CompanyCam', names('compnycam').join());
  check('by purpose', names('invoices').includes('QuickBooks') && names('invoices').includes('Xero') && !names('invoices').includes('Instagram'), names('invoices').slice(0, 10).join());
  check('by purpose: texting', names('texting').includes('Twilio') && names('texting').includes('SimpleTexting'), names('texting').slice(0, 10).join());
  check('the often used come first among equals', names('invoices')[0] === 'QuickBooks', names('invoices')[0]);
  check('nothing for nonsense or for nothing', names('qzxvwk').length === 0 && names('   ').length === 0, names('qzxvwk').join());

  // ---- the menu ----
  let t = setup([]);
  await t.ctrl.refresh({ silent: true });
  t.ctrl.openMenu();
  await settle();
  check('the menu has one search field at "Add a connector"', /Add a connector<\/div><button type="button" class="cm-find-field" data-cm-find="1">.*Search 360 apps/s.test(t.els['cm-popover'].innerHTML), t.els['cm-popover'].innerHTML.slice(0, 600));
  check('the list is not loaded until the search is opened', !t.calls.some((c) => c.url === '/api/vault/apps'));
  t.ctrl._handlePopoverClick(click({ 'data-cm-find': '1' }));
  await settle();
  check('pressing it opens the search with the cursor in the field', t.ctrl.finderOpen && t.els['cm-find-input'].focused === true && !t.ctrl.menuOpen);
  check('now it is loaded, once, with the owner\'s session', t.calls.filter((c) => c.url === '/api/vault/apps').length === 1 &&
    t.calls.find((c) => c.url === '/api/vault/apps').headers.Authorization === 'Bearer session');
  check('empty: a short row of what contractors and agencies use', /Often used/.test(body(t)) && /Housecall Pro/.test(body(t)) && /Jobber/.test(body(t)) &&
    (body(t).match(/data-cf-app=/g) || []).length === 8);
  t.ctrl.closeFinder();
  t.ctrl.openFinder();
  await settle();
  check('opened again it is not loaded again', t.calls.filter((c) => c.url === '/api/vault/apps').length === 1);

  t.ctrl.findType('google');
  const all = names('google').length;
  check('at most 8 rows and a "Show more"', all > 8 && (body(t).match(/data-cf-app=/g) || []).length === 8 && /data-cf-more/.test(body(t)), String(all));
  t.ctrl._cfClick(click({ 'data-cf-more': '1' }));
  check('"Show more" adds the next ones', (body(t).match(/data-cf-app=/g) || []).length === Math.min(16, all));
  t.ctrl.findType('invoices');
  check('a new word starts at 8 again', (body(t).match(/data-cf-app=/g) || []).length === 8);

  let none = setup([{ id: 'quickbooks', name: 'QuickBooks', category: 'Accounting', connected: false, platform_configured: true }], { canCreate: false });
  await none.ctrl.refresh({ silent: true });
  none.ctrl.openMenu();
  await settle();
  check('where nothing can be created there is no search field', /QuickBooks/.test(none.els['cm-popover'].innerHTML) && !/data-cm-find/.test(none.els['cm-popover'].innerHTML));

  // ---- one honest state each ----
  const detail = (a, ui) => finder.detailHtml(a, Object.assign({ row: null, canCreate: true, wished: false, busy: false, error: '' }, ui));
  const ready = detail(app('Stripe'));
  check('ready: steps, the vendor\'s page, set it up', /Ready to connect/.test(ready) && /<ol class="cc-steps"><li>/.test(ready) && /href="https:\/\/docs\.stripe\.com\/keys"/.test(ready) && /data-cf-start="stripe"/.test(ready));
  const tried = detail(app('Housecall Pro'));
  check('try: says it was not tried, gives the date, goes the guided way', /You can try it with a key/.test(tried) && /Nobody here has tried it/.test(tried) && /2026-12-23\. Menu names may have changed/.test(tried) && /data-cf-ask="housecall_pro"/.test(tried) && !/data-cf-start/.test(tried));
  const signin = detail(app('Jobber'));
  check('sign-in: says so and offers to be told', /Sign-in is being set up/.test(signin) && /data-cf-wish="jobber">Tell me when it is ready/.test(signin) && !/data-cf-(start|ask)/.test(signin));
  check('after asking it says noted, and promises no message', /Noted\./.test(detail(app('Jobber'), { wished: true })) && !/data-cf-wish|e-?mail|we will/i.test(detail(app('Jobber'), { wished: true })));
  check('shared: nothing to connect, no button', /Nothing to connect/.test(detail(app('Twilio'))) && !/data-cf-(start|ask|wish)/.test(detail(app('Twilio'))));
  const not = detail(app('Angi'));
  check('not possible: says so, with the other way that was checked', /Not possible yet/.test(not) && /My business, then Integrations/.test(not) && !/data-cf-(start|ask|wish)/.test(not));
  const unknown = directory.apps.find((a) => a.state === 'unchecked');
  check('not checked: the agent finds out', /Not checked yet/.test(detail(unknown)) && /Let your agent find out/.test(detail(unknown)));
  check('without the right to create there is nothing to press', !/data-cf-(start|ask)/.test(detail(app('Stripe'), { canCreate: false }) + detail(unknown, { canCreate: false })));
  const words = directory.apps.map((a) => detail(a) + finder.rowHtml(a, a.state)).join('').replace(/Your agent can [^<]*/g, '');
  check('the list never says anything is connected', !/\bconnected\b/i.test(words.replace(/is connected by signing in/g, '')), (words.match(/.{60}\bconnected\b.{30}/i) || [''])[0]);

  // ---- what is already there ----
  const builtin = { id: 'quickbooks', name: 'QuickBooks', category: 'Accounting', connected: false, platform_configured: true };
  t = await open([builtin]);
  t.ctrl.findType('quickbooks');
  check('an app the list already offers says so on its row', /data-cf-app="quickbooks".*?cm-find-state mine">In your list/s.test(body(t)), body(t));
  t.ctrl._cfClick(click({ 'data-cf-app': 'quickbooks' }));
  check('... and only offers to open that row', /data-cf-open="quickbooks"/.test(body(t)) && !/data-cf-wish/.test(body(t)));
  t.ctrl._cfClick(click({ 'data-cf-open': 'quickbooks' }));
  check('open shows that row with its real status', !t.ctrl.finderOpen && t.ctrl.modalOpen && t.ctrl.drawerKey === 'connector:quickbooks');
  check('an offer the server cannot make does not hide the real state', finder.rowFor(app('QuickBooks'), [Object.assign({}, builtin, { platform_configured: false })]) === null);
  const own = { id: 'cx_stripe', name: 'Stripe', custom: { card: { host: 'api.stripe.com' } } };
  check('a connector the owner made is found by its address', finder.rowFor(app('Stripe'), [own]) === own &&
    finder.rowFor(app('Stripe'), [{ id: 'cx_x', name: 'Stripe', custom: { card: { host: 'api.stripe.com.evil.example' } } }]) === null);

  // ---- a login the owner types in: the search leads to its fields ----
  const login = (id, name) => ({ id, name, type: 'multi_field', fields: [{ id: 'client_id', name: 'Client ID', secret: false }, { id: 'jwt', name: 'JWT' }] });
  t = await open([], { logins: [login('ringcentral', 'RingCentral')] });
  t.ctrl.findType('ringcentral');
  check('a login of this account says so on its row', /data-cf-app="ringcentral".*?cm-find-state mine">In your list/s.test(body(t)), body(t));
  t.ctrl._cfClick(click({ 'data-cf-app': 'ringcentral' }));
  check('... and pressing it opens its fields at once', !t.ctrl.finderOpen && t.ctrl.modalOpen && t.ctrl.drawerKey === 'login:ringcentral');
  check('... with the fields on the screen', /Client ID/.test(t.els['cm-explorer-modal'].innerHTML) && /JWT/.test(t.els['cm-explorer-modal'].innerHTML), t.els['cm-explorer-modal'].innerHTML.slice(0, 300));
  t = await open([], { logins: [login('stripe', 'Stripe')] });
  t.ctrl.findType('stripe');
  t.ctrl._cfClick(click({ 'data-cf-app': 'stripe' }));
  check('an app with a tested way in keeps that way', t.ctrl.finderOpen && /data-cf-start="stripe"/.test(body(t)));

  // ---- pressing ----
  t = await open([]);
  t.ctrl._cfClick(click({ 'data-cf-app': 'housecall_pro' }));
  t.ctrl._cfClick(click({ 'data-cf-ask': 'housecall_pro' }));
  check('"set it up with your agent" starts the guided creation with the name', t.sent.length === 1 && t.sent[0].startsWith('I want to connect Housecall Pro.') &&
    /connectors\/drafts/.test(t.sent[0]) && !t.ctrl.finderOpen, t.sent[0]);
  t = await open([]);
  t.ctrl.findType('qzxvwk');
  check('nothing found: the agent can look', /Let your agent find out/.test(body(t)));
  t.ctrl._cfClick(click({ 'data-cf-ask-typed': '1' }));
  check('... with what was typed', t.sent[0].startsWith('I want to connect qzxvwk.'), t.sent[0]);

  t = await open([]);
  t.ctrl._cfClick(click({ 'data-cf-app': 'jobber' }));
  await t.ctrl.findWish('jobber');
  const wish = t.calls.find((c) => c.method === 'POST');
  check('"tell me" goes to the server with nothing but the app', wish.url === '/api/vault/apps/jobber/wish' && wish.body === '{}' && /Noted\./.test(body(t)));

  t = await open([]);
  t.ctrl._cfClick(click({ 'data-cf-app': 'stripe' }));
  const id = await t.ctrl.findStart('stripe');
  await settle();
  check('"set it up" asks the server for the filled-in draft and opens its card', id === 'cx_stripe' &&
    t.calls.some((c) => c.url === '/api/vault/apps/stripe/start' && c.method === 'POST') && !t.ctrl.finderOpen && t.ctrl.drawerKey === 'connector:cx_stripe');
  t = await open([], { answer: (url) => (url.endsWith('/start') ? { ok: false, status: 409, json: async () => ({ error: EVIL }) } : null) });
  t.ctrl._cfClick(click({ 'data-cf-app': 'stripe' }));
  await t.ctrl.findStart('stripe');
  check('a refusal is shown, escaped, and the search stays', t.ctrl.finderOpen && /&lt;img/.test(body(t)) && !/<img src/.test(body(t)));

  // ---- text from the list is only text ----
  const evil = { id: EVIL, name: EVIL, cat: EVIL, does: EVIL, state: 'ready', note: EVIL, read: EVIL, steps: [EVIL], link: 'javascript:alert(1)', sites: [] };
  const drawn = detail(evil) + finder.rowHtml(evil, EVIL) + detail(Object.assign({}, evil, { state: EVIL }), { error: EVIL });
  check('everything from the list is escaped', !/<img/.test(drawn) && /&lt;img/.test(drawn), (drawn.match(/.{30}<img.{30}/) || [''])[0]);
  check('only https links are made', !/javascript:/.test(drawn) && !/href="http:/.test(detail(Object.assign({}, app('Stripe'), { link: 'http://docs.stripe.com/keys' }))));

  // ---- keyboard ----
  t = await open([]);
  t.ctrl.findType('jobber');
  t.ctrl._cfClick(click({ 'data-cf-app': 'jobber' }));
  t.ctrl.finderEscape();
  check('Escape goes back to the results first', t.ctrl.finderOpen && /data-cf-app="jobber"/.test(body(t)));
  t.ctrl.finderEscape();
  check('then closes', !t.ctrl.finderOpen && t.els['tp-plus-btn'].focused === true);
  const source = read('src/ui/connectors/FindApp.js');
  t = await open([]);
  t.ctrl.findType('jobber');
  const rows = [0, 1].map((n) => ({ n, getAttribute: () => 'jobber', focus() { t.doc.activeElement = this; } }));
  const input = t.els['cm-find-input'];
  input.focus = () => { t.doc.activeElement = input; };
  t.els['cm-finder'].querySelectorAll = () => rows;
  const key = (k) => t.ctrl._cfKey({ key: k, preventDefault() {} });
  input.focus();
  key('ArrowDown');
  const first = t.doc.activeElement === rows[0];
  key('ArrowDown');
  const second = t.doc.activeElement === rows[1];
  key('ArrowUp');
  key('ArrowUp');
  check('the arrows walk the results and come back to the field', first && second && t.doc.activeElement === input);
  key('Enter');
  check('Enter in the field opens the first', /data-cf-wish="jobber"/.test(body(t)));

  // ---- the focus stays in the box when the pressed button is written anew ----
  const focusBox = async (options) => {
    const f = await open([], options);
    const box = f.els['cm-finder-body'];
    let html = box.innerHTML, controls = {};
    const control = (selector) => {
      const m = selector.match(/^\[data-cf-([a-z-]+)="(.*)"\]$/);
      const tag = m && (html.match(new RegExp(`<button[^>]*data-cf-${m[1]}="${m[2]}"[^>]*>`)) || [])[0];
      if (!tag) return null;
      controls[selector] = controls[selector] || {
        disabled: / disabled/.test(tag), getAttribute: (n) => (n === `data-cf-${m[1]}` ? m[2] : null),
        focus(how) { if (!this.disabled) { f.doc.activeElement = this; this.how = how; } }
      };
      return controls[selector];
    };
    box.contains = (el) => el === box || Object.values(controls).includes(el);
    // As in a browser: writing the body anew takes the focus away from a control in it, and from nothing else.
    Object.defineProperty(box, 'innerHTML', { get: () => html, set: (v) => {
      if (Object.values(controls).includes(f.doc.activeElement)) f.doc.activeElement = null;
      html = v;
      controls = {};
    } });
    box.querySelector = control;
    box.setAttribute = (n, v) => { box[n] = v; };
    box.focus = function (how) { f.doc.activeElement = this; this.how = how; };
    return Object.assign(f, { box, press: (selector) => control(selector).focus() });
  };
  let f = await focusBox();
  const many = 'send';
  check('(a search that still has more after one "Show more")', names(many).length > 16, String(names(many).length));
  f.ctrl.findType(many);
  f.press('[data-cf-more="1"]');
  const before = f.doc.activeElement;
  f.ctrl._cfClick(click({ 'data-cf-more': '1' }));
  check('after "Show more" the focus is on the new "Show more"', f.doc.activeElement !== before && f.doc.activeElement &&
    f.doc.activeElement.getAttribute('data-cf-more') === '1' && f.doc.activeElement.how.preventScroll === true);
  f.ctrl.findType('jobber');
  f.ctrl._cfClick(click({ 'data-cf-app': 'jobber' }));
  f.press('[data-cf-wish="jobber"]');
  await f.ctrl.findWish('jobber');
  check('a button that is gone leaves the focus on the box', f.doc.activeElement === f.box && f.box.tabindex === '-1' && f.box.how.preventScroll === true);
  f = await focusBox({ answer: (url) => (url.endsWith('/start') ? { ok: false, status: 409, json: async () => ({ error: 'no' }) } : null) });
  f.ctrl._cfClick(click({ 'data-cf-app': 'stripe' }));
  f.press('[data-cf-start="stripe"]');
  await f.ctrl.findStart('stripe');
  check('a button that was only waiting gets the focus back', f.doc.activeElement && f.doc.activeElement !== f.box &&
    f.doc.activeElement.getAttribute('data-cf-start') === 'stripe');
  f.doc.activeElement = f.els['cm-find-input'];
  f.ctrl.findType('stripe');
  check('focus in the field is left in the field', f.doc.activeElement === f.els['cm-find-input']);

  // ---- what is typed is not lost, and a press is not sent twice ----
  t = await open([]);
  const field = t.els['cm-find-input'];
  field.value = 'jobb';
  t.ctrl.findType('jobb');
  const frame = t.els['cm-finder'].innerHTML;
  t.els['cm-finder-body'].innerHTML = 'as it was';
  t.ctrl.renderAll();
  check('a refresh of the list redraws neither the field nor unchanged results', t.els['cm-find-input'] === field && field.value === 'jobb' &&
    t.els['cm-finder'].innerHTML === frame && body(t) === 'as it was');
  t = await open([]);
  t.ctrl._cfClick(click({ 'data-cf-app': 'jobber' }));
  await Promise.all([t.ctrl.findWish('jobber'), t.ctrl.findWish('jobber')]);
  check('pressed twice while waiting, it is sent once', t.calls.filter((c) => c.method === 'POST').length === 1);

  // ---- the card of a connector out of the list ----
  const card = { kind: 'key', name: 'Stripe', summary: 's', host: 'api.stripe.com', docs_url: 'https://docs.stripe.com/keys', digest: 'd', verdict: null,
    auth_type: 'bearer', key_help: '1. One 2. Two', why: 'You picked it.', actions: [], test: { path: '/v1/balance' }, headers: {},
    listed: { app: 'stripe', checked: '2026-12-23', steps: ['One', EVIL], note: EVIL } };
  const item = { id: 'cx_stripe', name: 'Stripe', custom: { state: 'draft', card, share: true, key_storage_ready: true } };
  const shown = views.cardHtml(item) + views.formHtml(item, 'Connect', false, 'p') + views.detailsHtml(item);
  check('it says it is from the app list, not that the agent made it', /From the app list/.test(shown) && !/Your agent made this/.test(shown) && !/Why your agent/.test(shown));
  check('the owner\'s steps stand beside the field, escaped', /<ol class="cc-steps"><li>One<\/li><li>&lt;img/.test(shown) && !/<img/.test(shown) && /data-cc-input="key"/.test(shown));
  const agents = views.cardHtml({ id: 'x', custom: { card: Object.assign({}, card, { listed: null }) } });
  check('one the agent made still says so', /Your agent made this/.test(agents) && !/From the app list/.test(agents));
  const keyed = await open([Object.assign({ category: 'Your connectors', connected: false, platform_configured: true }, item,
    { custom: Object.assign({}, item.custom, { key_page: 'https://keys-a.example.com/keys/connector/cx_stripe', key_page_only: true }) })]);
  keyed.ctrl.closeFinder();
  keyed.ctrl.openExplorer(null, 'connector:cx_stripe');
  await settle();
  const drawer = keyed.els['cm-explorer-modal'].innerHTML;
  check('where the key has a page of its own the steps are still beside the way there', /1\. Get your key<\/strong><ol class="cc-steps"><li>One/.test(drawer) && /Check and enter key/.test(drawer) && !/data-cc-input="key"/.test(drawer));
  check('"See all" offers the search too', /data-cm-find="1">Find an app/.test(drawer));

  // ---- house rules ----
  const css = read('src/ui/connectors/ConnectorsMenu.css'), index_ = read('index.html');
  const mine = css.slice(css.indexOf('/* Search apps (FindApp.js)'));
  check('nothing is kept in the browser', !/localStorage|sessionStorage|indexedDB/.test(source));
  check('44px targets', /\.cm-find-field \{[^}]*min-height: 44px/.test(mine) && /\.cm-find-input \{[^}]*min-height: 44px/.test(mine) && /\.cm-find-row \{[^}]*min-height: 52px/.test(mine) && /\.cm-finder-body \.cm-btn \{\s*min-height: 44px/.test(mine) && /\.cm-finder-head \.cm-close-btn \{[^}]*height: 44px/.test(mine));
  check('no purple and no emojis', !/#(a855f7|8b5cf6|7c3aed|9333ea|a78bfa|c084fc|6366f1)|purple|violet/i.test(mine) && !/\p{Extended_Pictographic}/u.test(source + read('config/app-directory.json')));
  check('index.html loads FindApp.js between the two', index_.indexOf('connectors/CreateConnector.js') < index_.indexOf('connectors/FindApp.js') &&
    index_.indexOf('connectors/FindApp.js') > 0 && index_.indexOf('connectors/FindApp.js') < index_.indexOf('connectors/ConnectorsMenu.js'));

  if (failed) {
    console.log(`\n${failed} check(s) FAILED`);
    process.exit(1);
  }
  console.log('\nall find-app checks passed');
}

run().catch((err) => {
  console.error(err);
  process.exit(1);
});
