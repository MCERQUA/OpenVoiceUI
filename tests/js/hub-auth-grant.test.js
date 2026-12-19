// hub/_ovu/hub-auth.js mints the /uploads/ owner-media grant (SEC-062) so Hub thumbnails load.
const assert = require('assert');
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const src = fs.readFileSync(path.join(__dirname, '..', '..', 'hub', '_ovu', 'hub-auth.js'), 'utf8');

async function run({ grantStatus = 204, auth = true }) {
    const calls = [], listeners = {}, imgs = [{ complete: true, naturalWidth: 0, attrs: { src: '/uploads/a.png' }, getAttribute(k) { return this.attrs[k]; }, removeAttribute(k) { delete this.attrs[k]; }, setAttribute(k, v) { this.attrs[k] = v; } }];
    const cookie = [];
    const doc = {
        head: { appendChild(s) { doc._script = s; } }, createElement() { return { dataset: {} }; }, hidden: false,
        querySelectorAll() { return imgs; }, addEventListener(t, fn) { listeners[t] = fn; },
        set cookie(v) { cookie.push(v); }
    };
    const ctx = { document: doc, location: { pathname: '/hub/', search: '', hash: '', replace() {} }, console, setInterval() {}, Date, Promise,
        fetch: async (url, o) => { calls.push({ url, o }); return { ok: grantStatus < 400, status: grantStatus }; } };
    ctx.globalThis = ctx;
    ctx.JAMBOT_HUB = { auth, clerkPublishableKey: 'pk_test_x' };
    ctx.Clerk = { load: async () => {}, session: { getToken: async () => 'tok123' } };
    vm.createContext(ctx);
    vm.runInContext(src, ctx);
    if (doc._script) await doc._script.onload();
    return { calls, imgs, cookie, listeners };
}
(async () => {
    let r = await run({});
    const g = r.calls.find((c) => c.url === '/api/uploads/grant');
    assert.ok(g, 'the grant is requested');
    assert.strictEqual(g.o.method, 'POST');
    assert.strictEqual(g.o.credentials, 'same-origin');
    assert.strictEqual(g.o.headers.Authorization, 'Bearer tok123');
    assert.ok(r.cookie.some((c) => c.startsWith('__session=tok123')), 'session cookie still synced');
    assert.strictEqual(r.imgs[0].attrs.src, '/uploads/a.png', 'a broken /uploads/ picture is asked for again after the grant');
    console.log('PASS the Hub mints the uploads grant with the session token and retries broken pictures');
    r = await run({ grantStatus: 401 });
    assert.ok(r.calls.some((c) => c.url === '/api/uploads/grant'));
    console.log('PASS negative: a refused grant does not throw');
    r = await run({ auth: false });
    assert.strictEqual(r.calls.length, 0, 'auth off (local install): nothing is called');
    console.log('PASS negative: auth off -> no grant call');
})().catch((e) => { console.error('FAIL', e); process.exit(1); });
