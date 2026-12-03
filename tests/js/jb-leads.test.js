// jb-leads.test.js — the SDK's lead convert call (/jb/v1/jb.js): jb.leads.convert().
//
//   node tests/js/jb-leads.test.js
//
// jb.js runs in a vm with a fake location + fetch so the request it would send can be inspected.

const assert = require('assert');
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const SDK = fs.readFileSync(path.join(__dirname, '..', '..', 'jb', 'v1', 'jb.js'), 'utf8');

function loadSdk(pathname, calls) {
    const ctx = { location: { pathname }, console };
    ctx.window = ctx;
    ctx.fetch = (url, opts) => {
        calls.push({ url, opts });
        return Promise.resolve({ ok: true, status: 201, text: () => Promise.resolve('{"already":false,"lead_marked":true}') });
    };
    vm.createContext(ctx);
    vm.runInContext(SDK, ctx);
    return ctx.jb;
}

let failed = 0;
async function test(name, fn) {
    try { await fn(); console.log('ok  ', name); } catch (e) { failed++; console.log('FAIL', name, '\n', e); }
}

(async () => {
    await test('jb.leads.convert(id, opts) is one POST of /api/biz/v1/lead/<id>/convert with no tenant anywhere', async () => {
        const calls = [];
        const jb = loadSdk('/pages/leads.html', calls);
        const out = await jb.leads.convert('42', { job: { status: 'quoted' }, lead_status: 'won' });
        assert.strictEqual(out.lead_marked, true);
        assert.strictEqual(calls.length, 1);
        assert.strictEqual(calls[0].url, '/api/biz/v1/lead/42/convert');
        assert.strictEqual(calls[0].opts.method, 'POST');
        assert.deepStrictEqual(JSON.parse(calls[0].opts.body), { job: { status: 'quoted' }, lead_status: 'won' });
        assert.ok(!/tenant/i.test(calls[0].url + calls[0].opts.body + JSON.stringify(calls[0].opts.headers || {})));
    });
    await test('the id is encoded (no path games)', async () => {
        const calls = [];
        const jb = loadSdk('/pages/leads.html', calls);
        await jb.leads.convert('../contact/x');
        assert.strictEqual(calls[0].url, '/api/biz/v1/lead/..%2Fcontact%2Fx/convert');
    });
    if (failed) { console.log(`${failed} failed`); process.exit(1); }
    console.log('all passed');
})();
