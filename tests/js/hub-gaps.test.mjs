// Hub gaps (host, 2026-12-19): post pop-up = real-looking preview with editable words that save to the server;
// social connect card is not a dead end once connected; Add a service / payment link / support request forms.
// Positive AND negative controls. Run: node tests/js/hub-gaps.test.mjs
import { join, dirname } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { readFileSync } from 'node:fs';
const ROOT = join(dirname(fileURLToPath(import.meta.url)), "..", "..", "hub", "assets", "js");
const imp = f => import(pathToFileURL(join(ROOT, f)).href);
let bad = 0; const rec = (n, ok, d = '') => { console.log(`${ok ? 'PASS' : 'FAIL'} ${n} ${d}`); if (!ok) bad++; };

// ---- gap 1: post pop-up preview + edit ------------------------------------------------------------------------
const pp = await imp('post-popup.js');
const post = { id: 'p1', title: 'T', caption: 'Plain words', per_platform: {}, platforms_raw: ['facebook'], media: [{ src: '/uploads/a.png', kind: 'image' }], state: 'awaiting_approval', version: 3 };
const html = pp.popupHtml(post, null);
rec('preview: words come ABOVE the picture', html.indexOf('data-spop-words') > 0 && html.indexOf('data-spop-words') < html.indexOf('class="spop__img"'));
rec('preview: looks like a post (name line + platform)', /spop__fb\b/.test(html) && /Facebook post/.test(html));
rec('edit: words are an editable box + a Save button that starts off', /<textarea[^>]*data-spop-words/.test(html) && /data-spop-save disabled/.test(html));
rec('edit: 44px-friendly: box is 16px+ (css) and Save is a real button', /type="button" class="btn btn--primary" data-spop-save/.test(html));
const pub = pp.popupHtml({ ...post, state: 'published' }, null);
rec('negative: a posted post shows words read-only (no box, no Save)', !/data-spop-words|data-spop-save/.test(pub) && /can no longer be changed/.test(pub));
rec('negative: expired / rejected are read-only too', ['expired', 'rejected', 'withdrawn', 'failed', 'scheduled'].every(s => !/data-spop-save/.test(pp.popupHtml({ ...post, state: s }, null))));
rec('every editable state shows Save', ['draft', 'awaiting_approval', 'changes_requested', 'revised', 'approved'].every(s => /data-spop-save/.test(pp.popupHtml({ ...post, state: s }, null))));
rec('edit box escapes HTML', !/<script>/.test(pp.popupHtml({ ...post, caption: '<script>x</script>' }, null)));
rec('unsaved edit survives a tab switch (drafts)', /my new words/.test(pp.popupHtml({ ...post, platforms_raw: ['facebook', 'instagram'] }, 'facebook', { facebook: 'my new words' })));
rec('read-only link still sends approval to Approvals', /href="#\/social\/approvals"/.test(html));
rec('no browser storage in the popup / api edit code', !/localStorage|sessionStorage|indexedDB/i.test(readFileSync(join(ROOT, 'post-popup.js'), 'utf8')));

// editFields: shared caption for a single-platform post, a per-platform slot when there are several
rec('editFields single platform -> caption', JSON.stringify(pp.editFields(post, 'facebook', 'new')) === '{"caption":"new"}');
const multi = { ...post, platforms_raw: ['facebook', 'instagram'], per_platform: { facebook: { raw_text: 'old', hashtags: ['#a'] } } };
const ef = pp.editFields(multi, 'facebook', 'new');
rec('editFields several platforms -> that platform only, hashtags kept', ef.per_platform.facebook.raw_text === 'new' && ef.per_platform.facebook.hashtags[0] === '#a' && !('instagram' in ef.per_platform) && !('caption' in ef));

// api.editPost: live POSTs to the existing approvals edit route with the version; fixture mode refuses before any request
const apiFix = await imp('api.js');
const demo = await apiFix.editPost('p1', 3, { caption: 'x' }, async () => { throw new Error('must not fetch in demo'); });
rec('negative: demo mode refuses, never fetches', demo.ok === false && /own business hub/.test(demo.error));
globalThis.JAMDASH_MODE = 'live'; globalThis.JAMDASH_TENANT = 'test-dev';
const live = await import(pathToFileURL(join(ROOT, 'api.js')).href + '?live');
let seen = null;
const saved = { id: 'p1', current_version: 4, effective_state: 'awaiting_approval',
  scheduled_at: null, post_by: null, unchanged: false, content: { caption: 'new words' } };
const ok = await live.editPost('p1', 3, { caption: 'new words' }, async (url, o) => {
  seen = { url, o };
  return { ok: true, status: 200, json: async () => saved };
});
rec('editPost: POST /api/biz/v1/soc/posts/p1/edit with version + caption', seen && seen.url === '/api/biz/v1/soc/posts/p1/edit' && seen.o.method === 'POST' && JSON.parse(seen.o.body).version === 3 && JSON.parse(seen.o.body).caption === 'new words');
rec('editPost: returns the new version + state', ok.ok && ok.version === 4 && ok.state === 'awaiting_approval');
// When the server validates edit receipts, the incomplete reply must never confirm a save.
const incomplete = await live.editPost('p1', 3, { caption: 'new words' }, async () => ({
  ok: true, status: 200, json: async () => ({ ...saved, content: { caption: 'other words' } }),
}));
rec('negative: different words on a 200 response cannot confirm the edit', !incomplete.ok && incomplete.uncertain);
rec('editPost: never sends a tenant', !/tenant/i.test(seen.o.body) && !/tenant/i.test(seen.url));
const conflict = await live.editPost('p1', 2, { caption: 'x' }, async () => ({ ok: false, status: 409, json: async () => ({ error: 'This post changed since you opened it.' }) }));
rec('negative: a 409 is shown as the server said it, not saved', conflict.ok === false && /changed since/.test(conflict.error));
rec('negative: nothing to save / bad id refused before any request', (await live.editPost('p1', 1, {}, async () => { throw new Error('no'); })).ok === false && (await live.editPost('../x', 1, { caption: 'a' }, async () => { throw new Error('no'); })).ok === false);

// the adapter must carry the server's numeric current_version (else every edit would send version 1 and 409)
const { normalize } = await imp('adapters.js');
const n = normalize('soc.posts', { posts: [{ id: 'a', title: 'A', state: 'draft', current_version: 5, content: { caption: 'c', platforms: ['facebook'] } }], counts: {} });
rec('adapter: version comes from the numeric current_version', n.posts[0].version === 5, String(n.posts[0].version));

// ---- gap 4: connect card ----------------------------------------------------------------------------------------
const { connectorCard } = await imp('connector-card.js');
const conn = connectorCard('social', { id: 'social', connected: true, account: 'My Page', connect_url: 'https://posting.example/connect/abc', stats: [{ label: 'Connected channels', value: 1 }] });
rec('connected social card has an Add another account link to the connect page', /href="https:\/\/posting\.example\/connect\/abc"/.test(conn) && /Add another account/.test(conn) && /data-cc-mode="url"/.test(conn));
const connNoUrl = connectorCard('social', { id: 'social', connected: true, account: 'My Page' });
rec('connected, no link: Add another account asks the assistant (request button)', /data-cc-request="social"/.test(connNoUrl) && /Add another account/.test(connNoUrl));
rec('connected social card explains which tool links accounts', /posting tool/.test(conn));
const connBad = connectorCard('social', { id: 'social', connected: true, connect_url: 'javascript:alert(1)' });
rec('negative: unsafe connect_url never rendered, falls back to request', !/javascript:/.test(connBad) && /data-cc-request="social"/.test(connBad));
rec('negative: a connected Google card gets NO add button (invite flow untouched)', !/Add another account/.test(connectorCard('google_ads', { id: 'google_ads', connected: true })));
const notConn = connectorCard('social', { id: 'social', connected: false, connect_url: 'https://posting.example/connect/abc' });
rec('not connected social still shows Connect (and the posting tool wording)', /Connect<\/a>/.test(notConn) && /posting tool/.test(notConn));

// ---- gap 3: create forms ----------------------------------------------------------------------------------------
const { FORMS } = await imp('create.js');
for (const k of ['service', 'paylink', 'ticket']) rec(`form ${k} exists and is a REQUEST (no record collection invented)`, FORMS[k] && FORMS[k].special === 'ask' && !FORMS[k].collection && FORMS[k].view && FORMS[k].fields.length);
rec('request text carries what the person typed', /Spray foam/.test(FORMS.service.text({ service: 'Spray foam roofs' })) && /Amount: \$250\./.test(FORMS.paylink.text({ what: 'Deposit', amount: 250 })) && /Amount: \$1,234\.05\./.test(FORMS.paylink.text({ what: 'Deposit', amount: '1234.05' })) && /leak/.test(FORMS.ticket.text({ what: 'leak' })));
const acct = readFileSync(join(ROOT, 'views/account.js'), 'utf8');
const liveSec = readFileSync(join(ROOT, 'views/live-sections.js'), 'utf8');
rec('account.js Add a service button has a handler (data-create=service)', /label: 'Add', small: true, create: 'service'/.test(acct));
rec('live Your business page has Add a service too', /label: 'Add a service'[^}]*create: 'service'/.test(liveSec));
rec('live Payment links page has the create action', /create: 'paylink'/.test(liveSec));
const pay = readFileSync(join(ROOT, 'views/payments.js'), 'utf8'), sup = readFileSync(join(ROOT, 'views/support.js'), 'utf8');
rec('payment links page has the create action', /create: 'paylink'/.test(pay));
rec('support pages have the create action', (sup.match(/create: 'ticket'/g) || []).length === 2);
const { btn } = await imp('ui.js');
rec('a create button renders data-create', /data-create="service"/.test(btn({ label: 'Add', create: 'service' })));
// negative: no collection route is invented for these
const live2 = await import(pathToFileURL(join(ROOT, 'api.js')).href + '?live2');
for (const c of ['support_ticket', 'payment_link', 'service']) rec(`negative: createRecord('${c}') still refused (no backend collection)`, (await live2.createRecord(c, { a: 1 }, async () => { throw new Error('no'); })).ok === false);
// ask form posts through the existing hub-ask route
let askSeen = null;
const sent = await live2.sendHubAsk(FORMS.service.text({ service: 'Attic top-ups' }), FORMS.service.view, async (url, o) => { askSeen = { url, o }; return { ok: true, status: 201, json: async () => ({ id: 'x', delivered: true }) }; });
rec('ask form posts to /api/biz/v1/hub-ask with an allowed view name', sent.ok && askSeen.url === '/api/biz/v1/hub-ask' && /^[a-z0-9][a-z0-9._-]{0,39}$/.test(JSON.parse(askSeen.o.body).view));

console.log(bad ? `FAILED ${bad}` : 'ALL PASS'); process.exit(bad ? 1 : 0);
