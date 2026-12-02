// jb-feed.test.js — the card feed renderer (/jb/v1/feed.js) and jb.feed in the SDK (/jb/v1/jb.js).
//
//   node tests/js/jb-feed.test.js
//
// Control C1, renderer half: the SAME renderer draws both backends' answers (the contract samples in
// tests/fixtures/feed_contract/, which tests/test_biz_feed_contract.py proves meet the contract), and every
// tap keeps the contract's action semantics: If-Match + idem on the business backend, the same idem on a retry,
// a stale version reloads instead of overwriting, a source that could not be read is said, values are escaped,
// off-site links are never drawn, nothing is stored in the browser.

const assert = require('assert');
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const ROOT = path.join(__dirname, '..', '..');
const FEED = fs.readFileSync(path.join(ROOT, 'jb', 'v1', 'feed.js'), 'utf8');
const SDK = fs.readFileSync(path.join(ROOT, 'jb', 'v1', 'jb.js'), 'utf8');
const FIX = path.join(ROOT, 'tests', 'fixtures', 'feed_contract');
const BIZ = JSON.parse(fs.readFileSync(path.join(FIX, 'biz-feed.sample.json'), 'utf8'));
const MESH = JSON.parse(fs.readFileSync(path.join(FIX, 'mesh-items.sample.json'), 'utf8'));

const results = [];
async function test(name, fn) {
    try { await fn(); results.push([name, true]); console.log('PASS', name); } catch (e) { results.push([name, false]); console.log('FAIL', name, '\n  ', e && e.stack || e); }
}

function load(withSdk, fetchImpl) {
    const ctx = { console, location: { pathname: '/pages/home.html' }, Date, Math, JSON, Promise, setTimeout, clearTimeout };
    ctx.window = ctx;
    ctx.fetch = fetchImpl || (() => Promise.reject(new Error('no fetch')));
    vm.createContext(ctx);
    if (withSdk) vm.runInContext(SDK, ctx);
    vm.runInContext(FEED, ctx);
    return ctx;
}
function resp(status, body) {
    return Promise.resolve({ ok: status >= 200 && status < 300, status, text: () => Promise.resolve(JSON.stringify(body)) });
}
const clone = (o) => JSON.parse(JSON.stringify(o));

(async () => {
    await test('loads without a page and exposes the renderer', () => {
        const ctx = load(false);
        assert.strictEqual(ctx.jbFeed.contract, 'v1');
        assert.strictEqual(typeof ctx.jbFeed.mount, 'function');
    });

    await test('C1: the same renderer draws BOTH backends\' contract samples', () => {
        const f = load(false).jbFeed;
        for (const [name, raw] of [['biz', BIZ], ['mesh', MESH]]) {
            const n = f.normalizeList(raw);
            assert.ok(n.cards.length > 0, name);
            const html = f.listHtml({ view: 'all', cards: n.cards, next: n.next, counts: n.counts, sources: n.sources, fails: {} });
            for (const c of n.cards) {
                assert.ok(html.includes('data-jbf-card="' + c.id + '"'), name + ' card ' + c.id + ' drawn');
                assert.ok(html.includes(f.esc(c.title)), name + ' title drawn');
            }
        }
    });

    await test('buttons come from the card\'s own verbs, nothing more', () => {
        const f = load(false).jbFeed;
        const course = BIZ.cards.find((c) => c.verbs.includes('approve'));
        const record = BIZ.cards.find((c) => !c.verbs.includes('approve'));
        assert.ok(course && record, 'samples hold an approvable and a plain card');
        assert.ok(f.cardHtml(course).includes('data-jbf-verb="approve"'));
        assert.ok(!f.cardHtml(record).includes('data-jbf-verb="approve"'));
        assert.ok(!f.cardHtml(record).includes('Comment'), 'biz cards offer no comment yet: no button');
        const decision = MESH.items.find((c) => c.kind === 'decision');
        const open = f.cardHtml(decision, { open: decision.id });
        assert.ok(open.includes('data-jbf-verb="reject"') && open.includes('If you approve') && open.includes('Sample approve effect'));
        const cw = MESH.items.find((c) => c.verbs.includes('close_withdrawn'));
        assert.ok(f.cardHtml(cw).includes('data-jbf-verb="close_withdrawn"'));
        assert.ok(f.cardHtml(cw).includes('Where it landed'));
    });

    await test('values are escaped and off-site links / media are never drawn', () => {
        const f = load(false).jbFeed;
        const c = clone(BIZ.cards[0]);
        c.title = '<img src=x onerror=alert(1)>';
        c.body = '"><script>alert(2)</script>';
        c.source.url = 'javascript:alert(3)';
        c.media = [{ type: 'image', url: '//evil.example/x.png' }, { type: 'image', url: '/uploads/ok.png' }];
        const h = f.cardHtml(c);
        assert.ok(!h.includes('<img src=x') && !h.includes('<script>alert'), 'escaped');
        assert.ok(!h.includes('javascript:'), 'no javascript: link');
        assert.ok(!h.includes('evil.example'), 'no protocol-relative media');
        assert.ok(h.includes('/uploads/ok.png'), 'same-origin media kept');
    });

    await test('a source that could not be read is said, never drawn as nothing', () => {
        const f = load(false).jbFeed;
        const html = f.listHtml({ view: 'needs', cards: [], next: null, counts: {}, fails: {},
            sources: { course: { status: 'unreachable', reason: 'The course service could not be reached from this server' },
                social: { status: 'not_connected', reason: 'x' } } });
        assert.ok(html.includes('Not everything could be shown') && html.includes('could not be reached'));
        assert.ok(html.includes('Not connected yet: Social posts being prepared'));
        const quiet = f.listHtml({ view: 'needs', cards: [], next: null, counts: {}, fails: {}, sources: { course: { status: 'live', reason: '' } } });
        assert.ok(!quiet.includes('Not everything could be shown'));
    });

    await test('jb.feed.act sends If-Match = state_version and the idem; no version is refused before any call', async () => {
        const calls = [];
        const ctx = load(true, (url, opts) => { calls.push({ url, opts }); return resp(200, { card: BIZ.cards[0], state_version: 4, receipt: { state: 'saved' }, replayed: false }); });
        await ctx.jb.feed.act('c-0123456789', 'favorite', 3, { idem: 'k-12345678' });
        assert.strictEqual(calls[0].url, '/api/biz/v1/feed/c-0123456789/actions');
        assert.strictEqual(calls[0].opts.headers['If-Match'], '3');
        assert.deepStrictEqual(JSON.parse(calls[0].opts.body), { verb: 'favorite', idem: 'k-12345678' });
        let err = null;
        try { await ctx.jb.feed.act('c-0123456789', 'favorite'); } catch (e) { err = e; }
        assert.ok(err && err.code === 'if_match_required');
        assert.strictEqual(calls.length, 1);
        await ctx.jb.feed.list({ view: 'needs', limit: 5 });
        assert.strictEqual(calls[1].url, '/api/biz/v1/feed?view=needs&limit=5');
        assert.ok(/^[A-Za-z0-9_.:-]{8,80}$/.test(ctx.jb.feed.idem()), 'fresh idem fits the server rule');
    });

    await test('a failed tap keeps its idem: the retry sends the SAME key (one action, never two)', async () => {
        const posts = [];
        let fail = true;
        const ctx = load(true, (url, opts) => {
            if (opts.method === 'POST') {
                posts.push(JSON.parse(opts.body).idem);
                if (fail) return resp(502, { error: 'course service did not confirm', code: 'course_unreachable' });
                const c = clone(BIZ.cards.find((x) => x.verbs.includes('approve')));
                c.mine.approved_at = '2026-12-02T00:00:00Z'; c.needs_you = false; c.verbs = c.verbs.filter((v) => v !== 'approve');
                return resp(200, { card: c, state_version: 1, receipt: { system: 'course' }, replayed: false });
            }
            return resp(200, BIZ);
        });
        const ctl = ctx.jbFeed.createController(ctx.jbFeed.bizBackend());
        await ctl.setView('all');
        const card = ctl.state.cards.find((c) => c.verbs.includes('approve'));
        await ctl.act(card.id, 'approve');
        assert.ok(ctl.state.fails[card.id], 'failure kept for retry');
        assert.ok(ctx.jbFeed.listHtml(ctl.state).includes('Tap to retry'));
        fail = false;
        await ctl.retry(card.id);
        assert.strictEqual(posts.length, 2);
        assert.strictEqual(posts[0], posts[1], 'retry reused the idempotency key');
        assert.ok(!ctl.state.fails[card.id]);
        const after = ctl.state.cards.find((c) => c.id === card.id);
        assert.ok(after && after.mine.approved_at, 'the card shows the server\'s answer');
        // a NEW tap (not a retry) gets a new key
        await ctl.act(card.id, 'favorite');
        assert.notStrictEqual(posts[2], posts[0]);
    });

    await test('a stale version (409) reloads the card and never overwrites', async () => {
        const seen = [];
        const fresh = clone(BIZ.cards[0]); fresh.mine.favorite = true; fresh.state_version = 7;
        const ctx = load(true, (url, opts) => {
            seen.push((opts.method || 'GET') + ' ' + url);
            if (opts.method === 'POST') return resp(409, { error: 'This card changed since you loaded it.', code: 'version_conflict', state_version: 7 });
            if (url.indexOf('/feed/') !== -1) return resp(200, fresh);
            return resp(200, BIZ);
        });
        const ctl = ctx.jbFeed.createController(ctx.jbFeed.bizBackend());
        await ctl.setView('all');
        await ctl.act(BIZ.cards[0].id, 'favorite');
        assert.deepStrictEqual(seen.filter((s) => s.startsWith('POST')).length, 1, 'no blind second POST');
        assert.ok(seen.some((s) => s === 'GET /api/biz/v1/feed/' + BIZ.cards[0].id), 'the card was re-read');
        const now = ctl.state.cards.find((c) => c.id === BIZ.cards[0].id);
        assert.strictEqual(now.state_version, 7);
        assert.ok(!ctl.state.fails[BIZ.cards[0].id], 'a conflict is not a "tap to retry"');
    });

    await test('archive takes the card out of Needs you (contract action semantics)', async () => {
        const needs = { cards: BIZ.cards.filter((c) => c.needs_you), counts: BIZ.counts, sources: BIZ.sources, next_cursor: null };
        const target = needs.cards[0];
        const ctx = load(true, (url, opts) => {
            if (opts.method === 'POST') {
                const c = clone(target); c.mine.archived_at = '2026-12-02T00:00:00Z';
                return resp(200, { card: c, state_version: 1, receipt: { state: 'saved' }, replayed: false });
            }
            return resp(200, needs);
        });
        const ctl = ctx.jbFeed.createController(ctx.jbFeed.bizBackend());
        await ctl.setView('needs');
        assert.ok(ctl.state.cards.some((c) => c.id === target.id));
        await ctl.act(target.id, 'archive');
        assert.ok(!ctl.state.cards.some((c) => c.id === target.id));
        assert.strictEqual(ctx.jbFeed.inView({ mine: { archived_at: 'x' } }, 'done'), true);
        assert.strictEqual(ctx.jbFeed.inView({ mine: { favorite: false } }, 'favorites'), false);
    });

    await test('the mesh backend reads the operator feed shape and sends its action body', async () => {
        const calls = [];
        const ctx = load(false);
        const be = ctx.jbFeed.meshBackend({ fetch: (u, o) => { calls.push({ u, o }); return o.method === 'POST' ?
            resp(200, { ok: true, duplicate: true, action: { receipt: { to: 'the platform host' } }, item: MESH.items[0] }) : resp(200, MESH); } });
        const r = await be.list('all', 0, 30);
        assert.strictEqual(calls[0].u, '/api/mesh/cards/v1/items?view=all&cursor=0&limit=30');
        assert.strictEqual(r.cards.length, MESH.items.length);
        const a = await be.act(MESH.items[0], 'comment', { text: 'hello', idem: 'abcdefgh1' });
        assert.deepStrictEqual(JSON.parse(calls[1].o.body), { verb: 'comment', text: 'hello', idem: 'abcdefgh1' });
        assert.strictEqual(a.replayed, true);
        assert.strictEqual(a.card.id, MESH.items[0].id);
        let err = null;
        const be2 = ctx.jbFeed.meshBackend({ fetch: () => resp(409, { ok: false, error: { code: 'ACTION_REFUSED', message: 'approve is not offered on this card' } }) });
        try { await be2.act(MESH.items[0], 'approve', { idem: 'abcdefgh2' }); } catch (e) { err = e; }
        assert.ok(err && err.status === 409 && /not offered/.test(err.message));
    });

    await test('another business\'s session: the page says so (403), no retry loop', async () => {
        let n = 0;
        const ctx = load(true, () => { n++; return resp(403, { error: 'not this business', code: 'not_this_business' }); });
        const ctl = ctx.jbFeed.createController(ctx.jbFeed.bizBackend());
        await ctl.setView('needs');
        assert.strictEqual(n, 1);
        assert.ok(/another business/.test(ctx.jbFeed.listHtml(ctl.state)));
    });

    await test('logo header: drawn from the server header at the set height, absent without a logo', () => {
        const f = load(false).jbFeed;
        const on = f.headerHtml({ header: { logo: '/uploads/logo.png', name: 'Acme', logo_height: 44 } });
        assert.ok(on.includes('src="/uploads/logo.png"') && on.includes('height:44px') && on.includes('alt="Acme"'));
        assert.ok(f.headerHtml({ header: { logo: '/uploads/logo.png', logo_height: 72 } }).includes('height:72px'));
        for (const h of [null, undefined, {}, { logo: null, logo_height: 44 }, { logo: 'https://evil.example/x.png' }, { logo: '/uploads/../x.png' }]) {
            assert.strictEqual(f.headerHtml({ header: h }), '', JSON.stringify(h));
        }
        assert.strictEqual(f.normalizeList(BIZ).header, BIZ.header || null);
    });

    await test('no browser storage anywhere in the renderer or the SDK', () => {
        for (const [name, src] of [['feed.js', FEED], ['jb.js', SDK]]) {
            assert.ok(!/\b(localStorage|sessionStorage|indexedDB)\s*[.\[]|document\.cookie/.test(src), name);
        }
    });

    const failed = results.filter((r) => !r[1]).length;
    console.log(`\n${results.length - failed}/${results.length} passed`);
    process.exit(failed ? 1 : 0);
})();
