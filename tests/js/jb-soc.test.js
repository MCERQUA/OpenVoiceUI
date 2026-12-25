// jb-soc.test.js — the post feed component (/jb/v1/social-approvals.js): one renderer for the page on the
// business's desktop and for the Hub's Social Media > Approvals view.
//
//   node tests/js/jb-soc.test.js
//
// What must hold: the buttons a person sees are the server's answer (never the page's guess); an owner action
// carries the version it was taken on and a stale one reloads instead of approving something unseen; every
// value is escaped and an off-site picture is never drawn; a list the server could not serve is SAID (sign in /
// not switched on / try again), never drawn as "no posts"; a background refresh never redraws under a person who
// is typing; nothing is stored in the browser; the look is JamDash tokens only (no colour of its own, 44px
// touch targets, no emoji).
//
// JBSOC_LIVE_OWNER / JBSOC_LIVE_TEAM (set by tests/test_post_feed.py) are lists the REAL backend just served
// for an owner and for a team login of the same business: the renderer must draw them with the right buttons.

const assert = require('assert');
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const ROOT = path.join(__dirname, '..', '..');
const SRC = fs.readFileSync(path.join(ROOT, 'jb', 'v1', 'social-approvals.js'), 'utf8');
const SAMPLE = JSON.parse(fs.readFileSync(path.join(ROOT, 'tests', 'fixtures', 'soc_feed', 'owner-list.sample.json'), 'utf8'));

const results = [];
async function test(name, fn) {
    try { await fn(); results.push([name, true]); console.log('PASS', name); } catch (e) { results.push([name, false]); console.log('FAIL', name, '\n  ', e && e.stack || e); }
}
function load(fetchImpl) {
    const ctx = { console, location: { pathname: '/pages/post-feed.html' }, Date, Math, JSON, Promise, setTimeout, clearTimeout, encodeURIComponent, Intl,
        FormData: function () { this.append = () => {}; } };
    ctx.window = ctx;
    ctx.fetch = fetchImpl || (() => Promise.reject(new Error('no fetch')));
    vm.createContext(ctx);
    vm.runInContext(SRC, ctx);
    return ctx.jbSoc;
}
function resp(status, body) {
    return Promise.resolve({ ok: status >= 200 && status < 300, status, text: () => Promise.resolve(JSON.stringify(body)) });
}
const clone = (o) => JSON.parse(JSON.stringify(o));
function post(over) {
    return Object.assign({
        id: 'p1', title: 'Winter special', state: 'awaiting_approval', effective_state: 'awaiting_approval', view: 'needs_me',
        current_version: 2, record_version: 5,
        content: { caption: 'Stay warm this winter.', hashtags: ['#Insulation'], media: [{ url: '/uploads/a.jpg', src: '/uploads/a.jpg', kind: 'image' }],
            per_platform: { instagram: { raw_text: 'IG words' } }, platforms: ['facebook', 'instagram'] },
        approvals: [], next_step: null, updated_at: '2026-01-05T10:00:00Z', you: { role: 'owner', can_approve: true, can_edit: true }
    }, over || {});
}
function list(posts, role) {
    const counts = { needs_me: 0, waiting: 0, changes: 0, approved: 0, scheduled: 0, published: 0, drafts: 0, problems: 0, closed: 0, all: 0 };
    posts.forEach((p) => { counts[p.view] += 1; counts.all += 1; });
    return { view: 'all', posts, counts, you: { role: role || 'owner', by: 'clerk:user_x' }, settings: { pause_all: false } };
}
/** A fake backend over fetch: records every request, answers from `routes`. */
function world(routes) {
    const calls = [];
    const f = (url, opts) => {
        calls.push({ url, method: opts.method, body: typeof opts.body === 'string' ? JSON.parse(opts.body) : opts.body, opts });
        const key = opts.method + ' ' + url;
        const r = routes[key];
        if (!r) return resp(500, { error: 'no route ' + key, code: 'test' });
        const out = typeof r === 'function' ? r(calls[calls.length - 1]) : r;
        return resp(out[0], out[1]);
    };
    const soc = load(f);
    const frames = [];
    const ctl = soc.createController(soc.socBackend(f), (S) => frames.push(soc.listHtml(S)), { signInHref: '/?redirect=%2Fpages%2Fpost-feed.html' });
    return { soc, ctl, calls, frames, last: () => frames[frames.length - 1] };
}
const LIST = 'GET /api/biz/v1/soc/posts?view=all';

(async () => {
    await test('loads without a page and exposes the component', () => {
        const soc = load();
        assert.strictEqual(soc.contract, 'v1');
        assert.strictEqual(typeof soc.mount, 'function');
    });

    await test('draws every post of the backend sample, picture first, with its words', () => {
        const soc = load();
        const n = soc.normalizeList(SAMPLE);
        assert.ok(n.cards.length >= 4, 'the sample holds several posts');
        const html = soc.listHtml({ view: 'all', cards: n.cards, counts: n.counts, ui: {}, loaded: true, settings: n.settings });
        for (const c of n.cards) {
            assert.ok(html.includes('data-jbs-card="' + soc.esc(c.id) + '"'), 'card ' + c.id);
            assert.ok(html.includes(soc.esc(c.title)), 'title of ' + c.id);
            const card = soc.cardHtml(c, {});
            assert.ok(card.indexOf('jbs-post__title') < card.indexOf('jbs-caption') && card.indexOf('jbs-caption') < card.indexOf('class="jbs-media'), 'title, then the words, then the picture, like a real post');
        }
    });

    await test('a waiting post tells the manager side who approves it, and tells nobody else', () => {
        const soc = load();
        const html = (over) => soc.cardHtml(soc.normalizeCard(post(over)), {});
        const team = { role: 'team', can_approve: false, can_edit: true };
        assert.ok(html({ view: 'waiting', you: team }).includes('The owner approves this post. You can ask for changes.'));
        assert.ok(!html().includes('data-jbs-who'), 'the owner has the button, not the sentence');
        assert.ok(!html({ view: 'waiting', you: { role: 'owner', can_approve: false, can_edit: true } }).includes('data-jbs-who'));
        assert.ok(!html({ view: 'waiting', you: { role: 'agent', can_approve: false, can_edit: true } }).includes('data-jbs-who'));
        assert.ok(!html({ view: 'waiting', you: {} }).includes('data-jbs-who'), 'no role from the server: nothing is claimed');
        ['draft', 'approved', 'published', 'withdrawn'].forEach((st) => assert.ok(!html({ state: st, effective_state: st, view: 'all', you: team }).includes('data-jbs-who'), st));
    });
    await test('the buttons are the server\'s answer: owner approves, team sends and asks, agent and view-only get none', () => {
        const soc = load();
        const owner = soc.cardHtml(soc.normalizeCard(post()), {});
        assert.ok(owner.includes('data-jbs-verb="approve"'));
        const team = soc.cardHtml(soc.normalizeCard(post({ view: 'waiting', you: { role: 'team', can_approve: false, can_edit: true } })), {});
        assert.ok(!team.includes('data-jbs-verb="approve"'), 'a team login is never offered Approve');
        assert.ok(team.includes('data-jbs-verb="changes"') && team.includes('data-jbs-verb="comment"'));
        const draft = soc.cardHtml(soc.normalizeCard(post({ state: 'draft', effective_state: 'draft', view: 'drafts', you: { role: 'team', can_approve: false, can_edit: true } })), {});
        assert.ok(draft.includes('data-jbs-verb="send"'));
        const creator = soc.cardHtml(soc.normalizeCard(post({ view: 'waiting', you: { role: 'owner', can_approve: false, can_edit: true } })), {});
        assert.ok(!creator.includes('data-jbs-verb="approve"'), 'an owner the server refuses (made the post) sees no Approve');
        const agent = soc.cardHtml(soc.normalizeCard(post({ you: { role: 'agent', can_approve: false, can_edit: true } })), {});
        assert.ok(!agent.includes('data-jbs-verb='), 'an agent key gets no buttons');
        const ro = soc.cardHtml(soc.normalizeCard({ id: 'feed:1', title: 'Imported', state: 'awaiting_approval', view: 'needs_me', platforms: ['facebook'], caption: 'x', media: [], read_only: true }), {});
        assert.ok(!ro.includes('data-jbs-verb=') && ro.includes('View only'));
        const published = soc.cardHtml(soc.normalizeCard(post({ state: 'published', effective_state: 'published', view: 'published', you: { role: 'owner', can_approve: false, can_edit: false } })), {});
        assert.ok(!published.includes('data-jbs-verb="approve"') && !published.includes('data-jbs-verb="changes"'));
    });

    await test('a published post shows where it is live and what it reached; a bad link or number is never drawn', () => {
        const soc = load();
        const pub = (over) => soc.cardHtml(soc.normalizeCard(post(Object.assign({ state: 'published', effective_state: 'published', view: 'published',
            you: { role: 'owner', can_approve: false, can_edit: false } }, over))), {});
        const ok = pub({ published_at: '2026-12-19T18:12:00Z', live_url: 'https://www.facebook.com/100/posts/200', live_verified: true,
            metrics: { reach: 42, likes: 5, comments: 1, shares: 0 } });
        assert.ok(ok.includes('href="https://www.facebook.com/100/posts/200"') && ok.includes('See it on Facebook'));
        assert.ok(ok.includes('rel="noopener noreferrer"'));
        assert.ok(ok.includes('Went out') && ok.includes('42 people') && ok.includes('>5<') && ok.includes('Comments'));
        assert.ok(!ok.includes('Being checked'), 'verified on the page: no hedge');
        const unchecked = pub({ live_url: 'https://www.facebook.com/100/posts/200', live_verified: false });
        assert.ok(unchecked.includes('Being checked on the page'));
        const evil = pub({ live_url: 'https://evil.example/x', metrics: { reach: '42<script>', likes: -1, comments: 1.5 } });
        assert.ok(!evil.includes('evil.example') && !evil.includes('See it on') && !evil.includes('Reached') && !evil.includes('Likes'));
        const js = pub({ live_url: 'javascript:alert(1)' });
        assert.ok(!js.includes('javascript:'));
        const notYet = soc.cardHtml(soc.normalizeCard(post({ live_url: 'https://www.facebook.com/1/posts/2', metrics: { reach: 9 } })), {});
        assert.ok(!notYet.includes('See it on') && !notYet.includes('Reached'), 'only a published card shows the live link + numbers');
        const failed = soc.cardHtml(soc.normalizeCard(post({ state: 'failed', effective_state: 'failed', view: 'scheduled', postiz_error: 'token expired' })), {});
        assert.ok(failed.includes('did not go out') && !failed.includes('token expired'), 'the owner hears not-done, never the defect');
    });

    await test('each platform shows its own words, else the shared caption', () => {
        const soc = load();
        const c = soc.normalizeCard(post());
        assert.strictEqual(soc.captionFor(c, 'instagram').text, 'IG words');
        assert.strictEqual(soc.captionFor(c, 'facebook').text, 'Stay warm this winter.');
        assert.ok(soc.cardHtml(c, { platform: 'instagram' }).includes('IG words'));
        assert.ok(soc.cardHtml(c, {}).includes('Stay warm this winter.'));
        assert.ok(soc.cardHtml(c, {}).includes('data-jbs-platform="instagram"'));
    });

    await test('a shared caption with platform headings is split: each tab shows only its own words', () => {
        const soc = load();
        const cap = 'FACEBOOK:\nfb words\n\n#tag\n\nINSTAGRAM:\nig words\n\nGOOGLE BUSINESS:\ngoogle words';
        const c = soc.normalizeCard(post({ content: { caption: cap, per_platform: {}, platforms: ['facebook', 'instagram', 'google_business'], media: [] } }));
        assert.ok(soc.captionFor(c, 'google_business').text === 'google words', 'Google tab is Google words');
        assert.ok(!soc.cardHtml(c, { platform: 'google_business' }).includes('FACEBOOK'), 'no Facebook text on the Google tab');
        assert.ok(soc.cardHtml(c, { platform: 'facebook' }).includes('fb words') && !soc.cardHtml(c, { platform: 'facebook' }).includes('ig words'));
        assert.ok(soc.cardHtml(c, {}).includes('Each tab is the words for that platform'), 'the tabs say what they do');
        const plain = soc.normalizeCard(post({ content: { caption: 'Plain one.\nNote: call us', per_platform: {}, platforms: ['facebook', 'instagram'], media: [] } }));
        assert.strictEqual(soc.captionFor(plain, 'instagram').text, 'Plain one.\nNote: call us', 'negative: no headings, shared caption stays whole');
    });

    await test('a post whose date passed says it was NOT posted and offers a new date', () => {
        const soc = load();
        const c = soc.normalizeCard(post({ state: 'awaiting_approval', effective_state: 'expired', view: 'drafts', post_by: '2020-01-01T00:00:00Z', you: { role: 'owner', can_approve: false, can_edit: false } }));
        const html = soc.cardHtml(c, {});
        assert.ok(html.includes('was not posted') && html.includes('Pick a new date'), 'plain words + next action');
        assert.ok(html.includes('data-jbs-verb="schedule"'), 'the date button is offered');
        const done = soc.cardHtml(soc.normalizeCard(post({ state: 'published', effective_state: 'published', view: 'published', you: { role: 'owner', can_approve: false, can_edit: false } })), {});
        assert.ok(!done.includes('was not posted'), 'negative: a published post never says it was not posted');
    });

    await test('Approve sends the version the person saw, then shows the server\'s card', async () => {
        const approved = post({ state: 'approved', effective_state: 'approved', view: 'approved', you: { role: 'owner', can_approve: false, can_edit: true }, next_step: 'Approved.' });
        let n = 0;
        const w = world({ [LIST]: () => [200, list(n++ ? [approved] : [post()])], 'POST /api/biz/v1/soc/posts/p1/approve': [200, approved] });
        await w.ctl.load(false);
        assert.strictEqual(w.ctl.state.view, 'needs_me', 'an owner with something waiting lands on Needs you');
        await w.ctl.act('p1', 'approve');
        const call = w.calls.find((c) => c.method === 'POST');
        assert.deepStrictEqual(call.body, { version: 2 });
        assert.strictEqual(call.opts.credentials, 'same-origin');
        assert.strictEqual(w.ctl.state.cards[0].state, 'approved');
        assert.strictEqual(w.ctl.state.counts.needs_me, 0);
        assert.ok(w.ctl.state.ui.p1.notice.includes('Approved'));
    });

    await test('a post that changed meanwhile (409) is reloaded, never approved unseen', async () => {
        const newer = post({ current_version: 3, content: Object.assign({}, post().content, { caption: 'New words' }) });
        let n = 0;
        const w = world({ [LIST]: () => [200, list([n++ ? newer : post()])],
            'POST /api/biz/v1/soc/posts/p1/approve': [409, { error: 'This post changed since you opened it.', code: 'stale_version', current_version: 3 }] });
        await w.ctl.load(false);
        await w.ctl.act('p1', 'approve');
        assert.strictEqual(w.calls.filter((c) => c.method === 'POST').length, 1, 'no second approve is sent by itself');
        assert.strictEqual(w.ctl.state.cards[0].version, 3);
        assert.ok(w.last().includes('New words') && w.last().includes('changed while you were looking'));
    });

    await test('a refused action says the server\'s sentence on the card and keeps the buttons', async () => {
        const w = world({ [LIST]: [200, list([post()])], 'POST /api/biz/v1/soc/posts/p1/approve': [403, { error: 'The person who made a post does not approve it', code: 'approver_is_creator' }] });
        await w.ctl.load(false);
        await w.ctl.act('p1', 'approve');
        assert.ok(w.last().includes('The person who made a post does not approve it'));
        assert.ok(!w.last().includes('approver_is_creator'), 'the code is never shown');
        assert.ok(w.last().includes('data-jbs-verb="approve"'));
    });

    await test('asking for a change sends what, the words and the version', async () => {
        const back = post({ state: 'changes_requested', effective_state: 'changes_requested', view: 'changes', you: { role: 'owner', can_approve: false, can_edit: true } });
        const w = world({ [LIST]: [200, list([post()])], 'POST /api/biz/v1/soc/posts/p1/request-changes': [200, back] });
        await w.ctl.load(false);
        w.ctl.openForm('p1', 'changes');
        assert.ok(w.last().includes('data-jbs-form="changes"') && w.last().includes('What should change?'));
        assert.ok(!w.last().includes('data-jbs-verb="approve"'), 'one thing at a time: the form replaces the buttons');
        await w.ctl.act('p1', 'changes', { kind: 'change_image', notes: 'Use the attic photo' });
        assert.deepStrictEqual(w.calls.find((c) => c.method === 'POST').body, { version: 2, kind: 'change_image', notes: 'Use the attic photo' });
        assert.strictEqual(w.ctl.state.ui.p1.form, null);
    });

    await test('a second tap while the first is in flight sends nothing', async () => {
        let release;
        const gate = new Promise((r) => { release = r; });
        const calls = [];
        const f = (url, opts) => {
            calls.push(opts.method + ' ' + url);
            if (opts.method === 'POST') return gate.then(() => resp(200, post({ state: 'approved', effective_state: 'approved', view: 'approved' })));
            return resp(200, list([post()]));
        };
        const soc = load(f);
        const ctl = soc.createController(soc.socBackend(f), () => {});
        await ctl.load(false);
        const first = ctl.act('p1', 'approve');
        await ctl.act('p1', 'approve');
        release();
        await first;
        assert.strictEqual(calls.filter((c) => c.startsWith('POST')).length, 1);
    });

    await test('values are escaped and an off-site picture is never drawn', () => {
        const soc = load();
        const evil = soc.normalizeCard(post({ title: '<script>alert(1)</script>', note: '"><img src=x onerror=1>',
            content: { caption: '<b onclick=x>hi</b>', hashtags: ['"><i>'], media: [{ src: 'https://evil.example/x.png', kind: 'image' }, { src: '//evil.example/y.png' }, { src: 'javascript:alert(1)' }], platforms: ['facebook"><u>'] } }));
        const html = soc.cardHtml(evil, {});
        assert.ok(!/<script>|<b onclick|<img src=x|<i>|<u>/.test(html), html);
        assert.ok(!html.includes('evil.example') && !html.includes('javascript:'));
        assert.ok(html.includes('No picture yet'));
        assert.strictEqual(soc.safePath('/uploads/a.png'), '/uploads/a.png');
        assert.strictEqual(soc.safePath('//x'), null);
    });

    await test('a list the server could not serve is SAID, never drawn as "no posts"', async () => {
        for (const [status, body, words] of [
            [401, { error: 'Unauthorized', code: 'auth_required' }, 'Sign in to see your posts'],
            [404, { error: 'x', code: 'pack_not_enabled' }, 'not switched on yet'],
            [403, { error: 'x', code: 'not_this_business' }, 'another business'],
            [500, { error: 'boom' }, 'could not be loaded']]) {
            const w = world({ [LIST]: [status, body] });
            await w.ctl.load(false);
            assert.ok(w.last().includes(words), status + ': ' + w.last());
            assert.ok(!w.last().includes('No posts yet') && !w.last().includes('all caught up'), String(status));
        }
        const w = world({ [LIST]: [500, {}] });
        await w.ctl.load(false);
        assert.ok(w.last().includes('data-jbs-refresh'), 'an error offers Try again');
        const s = world({ [LIST]: [401, {}] });
        await s.ctl.load(false);
        assert.ok(s.last().includes('href="/?redirect=%2Fpages%2Fpost-feed.html"'), 'sign-in comes back to this page');
    });

    await test('a failed background refresh keeps the posts on screen and says it is an old copy', async () => {
        let n = 0;
        const w = world({ [LIST]: () => (n++ ? [502, {}] : [200, list([post()])]) });
        await w.ctl.load(false);
        await w.ctl.poll();
        assert.ok(w.last().includes('data-jbs-card="p1"'));
        assert.strictEqual(w.ctl.state.stale, true);
        assert.ok(w.soc.headHtml(w.ctl.state, 'page').includes('Could not refresh'));
    });

    await test('a background refresh never redraws under a person who is typing', async () => {
        const w = world({ [LIST]: [200, list([post()])] });
        await w.ctl.load(false);
        w.ctl.openForm('p1', 'comment');
        const lists = () => w.calls.filter((c) => c.url.includes('/posts?view=all')).length;
        const before = w.calls.length, frames = w.frames.length, n = lists();
        await w.ctl.poll();
        assert.strictEqual(w.calls.length, before, 'no request while a form is open');
        assert.strictEqual(w.frames.length, frames, 'no redraw while a form is open');
        w.ctl.closeForm('p1');
        w.ctl.openCompose('');
        await w.ctl.poll();
        assert.strictEqual(lists(), n, 'no refresh while the composer is open');
        w.ctl.closeCompose();
        await w.ctl.poll();
        assert.strictEqual(lists(), n + 1);
    });

    await test('the two mounts stay in step: a change made elsewhere arrives on the next refresh', async () => {
        const approved = post({ state: 'approved', effective_state: 'approved', view: 'approved', you: { role: 'owner', can_approve: false, can_edit: true } });
        let n = 0;
        const w = world({ [LIST]: () => [200, list([n++ ? approved : post()])] });
        await w.ctl.load(false);
        assert.strictEqual(w.ctl.state.counts.needs_me, 1);
        await w.ctl.poll();                                            // the other mount approved it meanwhile
        assert.strictEqual(w.ctl.state.counts.needs_me, 0);
        assert.strictEqual(w.ctl.state.cards[0].state, 'approved');
    });

    await test('the first tab is what needs the person; empty tabs say so in plain words', () => {
        const soc = load();
        assert.strictEqual(soc.firstView({ needs_me: 2, waiting: 1 }, 'owner'), 'needs_me');
        assert.strictEqual(soc.firstView({ needs_me: 0, waiting: 3 }, 'team'), 'waiting');
        assert.strictEqual(soc.firstView({ needs_me: 0, changes: 1, waiting: 3 }, 'team'), 'changes');
        assert.strictEqual(soc.firstView({ needs_me: 0, waiting: 3 }, 'owner'), 'all');
        const html = soc.listHtml({ view: 'needs_me', cards: [], counts: {}, ui: {}, loaded: true, settings: {} });
        assert.ok(html.includes('You are all caught up'));
        const tabs = soc.tabsHtml({ view: 'needs_me', counts: { needs_me: 2, problems: 0, closed: 0 } });
        assert.ok(tabs.includes('Needs you') && tabs.includes('aria-selected="true"'));
        assert.ok(!tabs.includes('Problems') && !tabs.includes('Closed'), 'quiet tabs show only when they hold something');
        assert.ok(soc.tabsHtml({ view: 'all', counts: { problems: 1 } }).includes('Problems'));
        const paused = soc.listHtml({ view: 'all', cards: [], counts: {}, ui: {}, loaded: true, settings: { pause_all: true } });
        assert.ok(paused.includes('Posting is paused'));
    });

    await test('nothing is stored in the browser', () => {
        assert.ok(!/localStorage|sessionStorage|indexedDB|document\.cookie/i.test(SRC.replace(/\/\*[\s\S]*?\*\//g, '')));
    });

    await test('the look is JamDash tokens only: no colour of its own, no purple, 44px touch targets, no emoji', () => {
        const css = load().CSS;
        assert.ok(!/#[0-9a-fA-F]{3,8}\b/.test(css), 'a hex colour in the component CSS: use a JamDash token');
        assert.ok(!/\b(purple|violet|indigo|magenta|fuchsia)\b/i.test(SRC));
        const used = new Set((css.match(/var\(--[a-z0-9-]+/g) || []).map((v) => v.slice(4)));
        const tokens = fs.readFileSync(path.join(ROOT, 'hub', 'assets', 'css', 'jamdash.css'), 'utf8');
        const LAYOUT_HOOKS = new Set(['--jbs-cal-bleed']);       // a length a host page may set; never a colour
        for (const t of used) assert.ok(tokens.includes(t + ':') || LAYOUT_HOOKS.has(t), 'not a JamDash token: ' + t);
        assert.ok(!/(color|background|border-color|fill|stroke)\s*:\s*var\(--jbs-/.test(css), 'a layout hook used as a colour');
        assert.ok(used.size >= 20, 'the component is drawn from the token set');
        for (const sel of ['.jbs-btn{', '.jbs .jbs-chip{', '.jbs .jbs-seg__btn{', '.jbs-link{', '.jbs-kind span{']) {
            const at = css.indexOf(sel);
            assert.ok(at >= 0, sel);
            assert.ok(css.slice(at, css.indexOf('}', at)).includes('min-height:44px'), sel + ' is a 44px target');
        }
        assert.ok(css.includes('prefers-reduced-motion'));
        assert.ok(css.includes(':focus-visible'));
        assert.ok(!/[\u{1F000}-\u{1FAFF}\u{2600}-\u{27BF}]/u.test(SRC), 'no emoji');
    });

    await test('the mount element carries no attribute its own click handler acts on (a stray click must not redraw)', () => {
        const sel = SRC.match(/e\.target\.closest\('([^']+)'\)/)[1];
        const acts = new Set(sel.split(',').map((x) => x.replace(/[\[\]]/g, '')));
        assert.ok(acts.has('data-jbs-view') && acts.has('data-jbs-mode') && acts.size >= 12);
        const own = (SRC.match(/\bel\.setAttribute\('([^']+)'/g) || []).map((x) => x.match(/'([^']+)'/)[1]);
        assert.ok(own.length >= 4);
        for (const name of own) assert.ok(!acts.has(name), 'the mount element sets ' + name + ', which a click inside it would act on');
        assert.ok(/if \(!t \|\| t === el \|\| !el\.contains\(t\)\) return;/.test(SRC));
    });

    // ── the calendar ──────────────────────────────────────────────────────────────────────────────
    const CAL = 'GET /api/biz/v1/soc/calendar';
    const INTEG = 'GET /api/biz/v1/soc/integrations';
    const NOW = new Date(2026, 11, 18, 10, 0, 0);                    // Friday 18 December 2026, the person's own clock
    const at = (d, h, m) => new Date(2026, 11, d, h, m || 0).toISOString();
    function calWorld(routes, opts) {
        const calls = [];
        const f = (url, o) => {
            const body = o.body && typeof o.body === 'string' ? JSON.parse(o.body) : undefined;
            calls.push({ url, method: o.method, body });
            const bare = o.method + ' ' + url.split('?')[0];
            const r = routes[o.method + ' ' + url] || routes[bare];
            if (!r) return resp(500, { error: 'no route ' + bare });
            const out = typeof r === 'function' ? r(calls[calls.length - 1]) : r;
            return resp(out[0], out[1]);
        };
        const soc = load(f);
        const frames = [];
        const ctl = soc.createController(soc.socBackend(f), (S) => frames.push(soc.bodyHtml(S, NOW) + soc.composeHtml(S) + soc.headHtml(S, 'page')),
            Object.assign({ now: NOW }, opts || {}));
        return { soc, ctl, calls, last: () => frames[frames.length - 1] };
    }
    const calAnswer = (days, postiz) => ({ from: '2026-11-28', to: '2027-01-03', days, postiz_items: postiz || { state: 'not_connected', says: 'x' } });

    await test('the month is whole weeks, Sunday first; the week is seven days', () => {
        const soc = load();
        const dec = soc.gridDays(new Date(2026, 11, 1), 'month');
        assert.strictEqual(dec.length, 35);
        assert.strictEqual(dec[0].getDay(), 0);
        assert.strictEqual(soc.ymd(dec[0]), '2026-11-29');
        assert.strictEqual(soc.ymd(dec[34]), '2027-01-02');
        assert.strictEqual(soc.gridDays(new Date(2026, 7, 1), 'month').length, 42, 'a month that needs six weeks gets six');
        const wk = soc.gridDays(new Date(2026, 11, 18), 'week');
        assert.deepStrictEqual([wk.length, soc.ymd(wk[0]), soc.ymd(wk[6])], [7, '2026-12-13', '2026-12-19']);
    });

    await test('a post shows on the day the person will see it go out, earliest first, never twice', () => {
        const soc = load();
        const lateLocal = new Date(2026, 11, 20, 23, 30).toISOString();           // may be the 21st in UTC
        const by = soc.calendarItems(calAnswer({ '2026-12-21': [{ id: 'a', title: 'Late', state: 'approved', scheduled_at: lateLocal, platforms: ['facebook'] }],
            '2026-12-20': [{ id: 'b', title: 'Early', state: 'awaiting_approval', scheduled_at: at(20, 9), platforms: ['facebook'] }] },
            { state: 'connected', items: [{ id: 'z1', preview: 'Same post', publish_at: at(20, 9), state: 'scheduled', post_id: 'b', platform: 'facebook' },
                { id: 'z2', preview: 'Made in the\n scheduler', publish_at: at(20, 12), state: 'published', platform: 'facebook', channel_id: 'c1', url: 'https://social.example/p/1' },
                { id: 'z2', preview: 'the same item twice', publish_at: at(20, 12), state: 'published', platform: 'facebook' },
                { id: 'z3', preview: 'x'.repeat(300), publish_at: at(20, 13), state: 'failed', platform: 'facebook', url: 'javascript:alert(1)' }] }));
        assert.deepStrictEqual(Array.from(by['2026-12-20'], (i) => i.title), ['Early', 'Made in the scheduler', 'x'.repeat(89) + '\u2026', 'Late']);
        assert.deepStrictEqual([by['2026-12-20'][1].source, by['2026-12-20'][1].state, by['2026-12-20'][1].url], ['scheduler', 'published', 'https://social.example/p/1']);
        assert.strictEqual(by['2026-12-20'][2].url, '', 'only an https link is ever a link');
        const off = soc.calendarItems(calAnswer({}, { state: 'not_connected', items: [{ id: 'ghost', title: 'Ghost', scheduled_at: at(20, 9) }] }));
        assert.deepStrictEqual(Object.keys(off), [], 'a scheduler that is not connected contributes nothing');
    });

    await test('the calendar draws the month, the picked day and each platform\'s connection, in words', async () => {
        const days = { '2026-12-20': [{ id: 'p1', title: 'Winter special', state: 'awaiting_approval', scheduled_at: at(20, 15), platforms: ['facebook'], view: 'needs_me' }] };
        const w = calWorld({ [LIST]: [200, list([post({ scheduled_at: at(20, 15) })])], [CAL]: [200, calAnswer(days)],
            [INTEG]: [200, { connected: true, accounts: [{ id: 'c1', name: 'Example Client', platform: 'facebook', connected: true }] }] }, { mode: 'calendar' });
        await w.ctl.load(false);
        const html = w.last();
        assert.ok(html.includes('December 2026') && html.includes('data-jbs-day="2026-12-20"'));
        assert.ok(/data-jbs-day="2026-12-18"[^>]*>/.test(html) && html.includes('is-today'));
        assert.ok(html.includes('Winter special') && html.includes('jbs-ev--warn'));
        assert.ok(/aria-label="Sunday, December 20, 1 post"/.test(html), 'a day says what it holds, not colour alone');
        assert.ok(html.includes('Connected') && html.includes('Example Client'));
        assert.ok(html.includes('Your scheduler is not connected yet'), 'the scheduler state is said');
        const cal = w.calls.find((c) => c.url.includes('/calendar'));
        assert.ok(/from=2026-11-28&to=2027-01-03/.test(cal.url), cal.url);
        w.ctl.calSelect('2026-12-20');
        assert.ok(w.last().includes('data-jbs-pick="p1"') && w.last().includes('Plan a post for this day'));
        w.ctl.calPick('p1');
        assert.ok(w.last().includes('data-jbs-card="p1"') && w.last().includes('data-jbs-verb="approve"'), 'the approval feed is one tap from the calendar');
        await w.ctl.calMove(1);
        assert.ok(w.last().includes('January 2027'));
        await w.ctl.calSpan('week');
        assert.ok(w.last().includes('jbs-cal__grid--week'));
    });

    await test('a post line on its day opens that post (same card, same role gating); a scheduler line does not', async () => {
        const days = { '2026-12-20': [{ id: 'p1', title: 'Winter special', state: 'awaiting_approval', scheduled_at: at(20, 15), platforms: ['facebook'], view: 'needs_me' }] };
        const run = async (role, extra) => {
            const w = calWorld({ [LIST]: [200, list([post({ scheduled_at: at(20, 15), you: { role, can_approve: role === 'owner', can_edit: true } })])],
                [CAL]: [200, calAnswer(days, extra)], [INTEG]: [200, { accounts: [] }] }, { mode: 'calendar' });
            await w.ctl.load(false);
            return w;
        };
        const cust = await run('owner');
        const line = /<span class="jbs-ev[^"]*" role="button" tabindex="0" data-jbs-evpick="p1" data-jbs-evday="2026-12-20"[^>]*>/.exec(cust.last());
        assert.ok(line, 'the line is a focusable button that names its post and its day');
        assert.ok(/aria-label="Open post: Winter special"/.test(line[0]));
        assert.ok(!cust.last().includes('data-jbs-card="p1"'), 'nothing is open before the click');
        cust.ctl.calOpen('2026-12-20', 'p1');
        assert.ok(cust.last().includes('data-jbs-card="p1"') && cust.last().includes('data-jbs-verb="approve"'), 'the click opens that post\'s card');
        assert.ok(cust.ctl.state.cal.sel === '2026-12-20' && cust.ctl.state.cal.picked === 'p1');
        for (const v of ['edit', 'picture', 'share']) assert.ok(!cust.last().includes('data-jbs-verb="' + v + '"'), 'a customer still does not see ' + v);
        const mgr = await run('team');
        mgr.ctl.calOpen('2026-12-20', 'p1');
        assert.ok(mgr.last().includes('data-jbs-verb="edit"') && mgr.last().includes('data-jbs-verb="picture"') && mgr.last().includes('data-jbs-verb="share"'), 'the manager keeps the manager buttons');
        const sy = await run('owner', { state: 'connected', as_of: at(18, 9), platforms: ['facebook'],
            items: [{ id: 'z9', platform: 'facebook', channel_id: 'c1', state: 'scheduled', publish_at: at(20, 11), preview: 'Open house', url: 'https://social.example/p/9' }] });
        assert.ok(sy.last().includes('Open house') && !sy.last().includes('data-jbs-evpick="scheduler:z9"') && !sy.last().includes('data-jbs-evpick="z9"'), 'a scheduler line is not a post to open here');
    });

    await test('not connected and not checked are different things, and nothing is made up', async () => {
        const none = calWorld({ [LIST]: [200, list([])], [CAL]: [200, calAnswer({})], [INTEG]: [200, { connected: false, accounts: [], says: 'No social accounts linked yet.' }] }, { mode: 'calendar' });
        await none.ctl.load(false);
        assert.ok(none.last().includes('Not connected yet') && !none.last().includes('Not checked'));
        assert.ok(none.last().includes('Nothing is planned for this day'));
        assert.ok(!none.last().includes('jbs-ev--'), 'no item is drawn that the server did not send');
        const cant = calWorld({ [LIST]: [200, list([])], [CAL]: [200, calAnswer({})], [INTEG]: [502, {}] }, { mode: 'calendar' });
        await cant.ctl.load(false);
        assert.ok(cant.last().includes('Not checked') && !cant.last().includes('Not connected yet'));
        const calDown = calWorld({ [LIST]: [200, list([])], [CAL]: [500, {}], [INTEG]: [200, { accounts: [] }] }, { mode: 'calendar' });
        await calDown.ctl.load(false);
        assert.ok(calDown.last().includes('The calendar could not be loaded'));
        const synced = calWorld({ [LIST]: [200, list([])], [INTEG]: [200, { accounts: [] }], [CAL]: [200, calAnswer({}, { state: 'connected', as_of: at(18, 9), platforms: ['facebook'],
            items: [{ id: 'z9', platform: 'facebook', channel_id: 'c1', state: 'scheduled', publish_at: at(18, 15), preview: 'Open house on Saturday', url: 'https://social.example/p/9' }] })] }, { mode: 'calendar' });
        await synced.ctl.load(false);
        const sy = synced.last();
        assert.ok(sy.includes('In step with your scheduler, last checked'));
        assert.ok(sy.includes('Open house on Saturday') && sy.includes('In your scheduler'), 'a scheduler item is drawn apart from the posts planned here');
        assert.ok(sy.includes('href="https://social.example/p/9" target="_blank" rel="noopener noreferrer"'));
        assert.ok(!sy.includes('data-jbs-pick="scheduler:z9"'), 'a scheduler item is not a post to approve here');
        for (const [state, words] of [['not_synced', 'has not been read yet'], ['unknown', 'could not read your scheduler'], ['not_connected', 'is not connected yet']]) {
            const w = calWorld({ [LIST]: [200, list([])], [INTEG]: [200, { accounts: [] }],
                [CAL]: [200, calAnswer({}, { state, says: 'x', items: [{ id: 'g', publish_at: at(18, 9), preview: 'Ghost' }] })] }, { mode: 'calendar' });
            await w.ctl.load(false);
            assert.ok(w.last().includes(words), state);
            assert.ok(!w.last().includes('Ghost'), state + ': nothing is drawn unless the scheduler is connected');
        }
    });

    await test('an answer that has not come is never stated as one: days, connection and scheduler', async () => {
        const w = calWorld({ [LIST]: [200, list([])], [CAL]: [200, calAnswer({})], [INTEG]: [200, { accounts: [] }] }, { mode: 'calendar' });
        const before = w.soc.calendarHtml(w.ctl.state, NOW);
        for (const words of ['Getting your posts', ', still loading"', 'Checking', 'Looking now.', 'Looking for your scheduler']) assert.ok(before.includes(words), words);
        for (const words of ['Nothing is planned for this day', ', no posts"', 'We could not check this just now', 'Your scheduler is not connected yet']) assert.ok(!before.includes(words), words);
        await w.ctl.load(false);
        for (const words of ['Nothing is planned for this day', ', no posts"', 'Not connected yet', 'Your scheduler is not connected yet']) assert.ok(w.last().includes(words), words);
        const down = calWorld({ [LIST]: [200, list([])], [CAL]: [500, {}], [INTEG]: [502, {}] }, { mode: 'calendar' });
        await down.ctl.load(false);
        for (const words of ['The posts for this day could not be read.', ', not read"', 'Not checked', 'We could not check this just now.', 'We could not read your scheduler just now.']) assert.ok(down.last().includes(words), words);
        assert.ok(!down.last().includes('Nothing is planned for this day'));
    });

    // ── the composer ──────────────────────────────────────────────────────────────────────────────
    await test('Facebook only for now: Instagram and Google are never offered, however connected or switched on', () => {
        const soc = load();
        const connected = soc.channelsOf({ accounts: [{ platform: 'facebook', name: 'Example Client', connected: true }, { platform: 'instagram', name: '@example', connected: true },
            { platform: 'google_business', name: 'Example Client', connected: true }] });
        // the server says Facebook only (or says nothing: an older server) even though the business switched the others on
        const wide = ['facebook', 'instagram', 'google_business'];
        for (const settings of [{ platforms_enabled: wide, allowed_platforms: ['facebook'] }, { platforms_enabled: wide }]) {
            assert.deepStrictEqual([...soc.composePlatforms(connected, settings)], ['facebook']);
            const html = soc.composeHtml({ loaded: true, role: 'team', compose: { open: true }, channels: connected, settings });
            assert.ok(html.includes('value="facebook"'), 'Facebook is offered');
            assert.ok(!html.includes('value="instagram"') && !html.includes('value="google_business"') && !/Instagram|Google/.test(html), 'no other platform is shown in the composer');
        }
    });

    await test('the composer offers Facebook first, and another platform only once it is connected', () => {
        const soc = load();
        // the server widens the list in ONE place (allowed_platforms); the composer follows it
        const settings = { platforms_enabled: ['facebook', 'instagram', 'google_business'], allowed_platforms: ['facebook', 'instagram', 'google_business'] };
        assert.deepStrictEqual([...soc.composePlatforms(soc.channelsOf({ accounts: [] }), settings)], ['facebook']);
        assert.deepStrictEqual([...soc.composePlatforms(soc.channelsOf(null), settings)], ['facebook']);
        const two = soc.channelsOf({ accounts: [{ platform: 'Facebook', name: 'Example Client', connected: true }, { platform: 'instagram', name: '@example', connected: true },
            { platform: 'linkedin', name: 'x', connected: true }, { platform: 'google_business', name: 'gone', connected: false }] });
        assert.deepStrictEqual([...soc.composePlatforms(two, settings)], ['facebook', 'instagram'], 'linkedin is not switched on; the Google one is not connected');
        const html = soc.composeHtml({ loaded: true, role: 'team', compose: { open: true }, channels: soc.channelsOf({ accounts: [] }), settings });
        assert.ok(html.includes('value="facebook"') && !html.includes('value="instagram"'));
        assert.ok(html.includes('Facebook is not connected yet') && html.includes('Nothing goes out until the owner approves it'));
        assert.strictEqual(soc.composeHtml({ loaded: true, role: 'agent', compose: { open: true }, channels: two, settings }), '', 'an agent key gets no composer');
        assert.ok(!soc.headHtml({ loaded: true, role: 'agent', counts: {}, compose: {} }, 'page').includes('New post'));
        assert.ok(soc.headHtml({ loaded: true, role: 'owner', counts: {}, compose: {} }, 'hub').includes('New post'));
    });

    await test('a new post is sent as the contract says: words, picture, where, when, and for approval', async () => {
        const made = post({ id: 'n1', title: 'Spring tune-up', view: 'waiting' });
        const w = calWorld({ [LIST]: [200, list([post()], 'team')], 'POST /api/biz/v1/soc/posts': [201, made], [CAL]: [200, calAnswer({})],
            [INTEG]: [200, { accounts: [{ platform: 'facebook', name: 'Example Client', connected: true }] }] });
        await w.ctl.load(false);
        await w.ctl.openCompose('2026-12-22');
        assert.ok(w.last().includes('data-jbs-form="compose"') && w.last().includes('value="2026-12-22"'));
        w.ctl.state.compose.media = { url: '/uploads/spring.jpg', kind: 'image' };
        await w.ctl.create({ title: '  Spring tune-up ', caption: 'Book early.', platforms: ['facebook'], date: '2026-12-22', time: '14:30' }, true);
        const sent = w.calls.find((c) => c.method === 'POST' && c.url.endsWith('/soc/posts')).body;
        assert.strictEqual(sent.scheduled_at, new Date(2026, 11, 22, 14, 30).toISOString().replace('.000Z', 'Z'));
        delete sent.scheduled_at;
        const tz = sent.tz; delete sent.tz;
        assert.ok(tz === undefined || typeof tz === 'string');
        assert.deepStrictEqual(sent, { title: 'Spring tune-up', caption: 'Book early.', platforms: ['facebook'], send: true, media: [{ url: '/uploads/spring.jpg', kind: 'image' }] });
        assert.strictEqual(w.ctl.state.compose.open, false);
        assert.strictEqual(w.ctl.state.flash, 'Sent to the owner for approval.');
        assert.strictEqual(w.ctl.state.cal.sel, '2026-12-22', 'the calendar lands on the day it was planned for');
        // an owner who wrote it: the server says whether they may approve their own post, and the words follow it
        for (const [can, words] of [[false, 'Sent for approval. A post you wrote is approved by another owner.'], [true, 'Saved. It is waiting for your approval.']]) {
            const o = calWorld({ [LIST]: [200, list([post()], 'owner')], [INTEG]: [200, { accounts: [] }],
                'POST /api/biz/v1/soc/posts': [201, post({ id: 'n9', you: { role: 'owner', can_approve: can, can_edit: true } })] });
            await o.ctl.load(false);
            await o.ctl.openCompose('');
            await o.ctl.create({ title: 'T', caption: '', platforms: ['facebook'] }, true);
            assert.strictEqual(o.ctl.state.flash, words);
        }
    });

    await test('a draft is saved as a draft; a post with no title or no platform is not sent at all; a refusal is said', async () => {
        let answer = [201, post({ id: 'n2', state: 'draft', view: 'drafts' })];
        const w = calWorld({ [LIST]: [200, list([], 'owner')], 'POST /api/biz/v1/soc/posts': () => answer, [INTEG]: [200, { accounts: [] }] });
        await w.ctl.load(false);
        await w.ctl.openCompose('');
        const posts = () => w.calls.filter((c) => c.method === 'POST');
        await w.ctl.create({ title: '   ', caption: 'x', platforms: ['facebook'] }, true);
        await w.ctl.create({ title: 'T', caption: 'x', platforms: [] }, true);
        assert.strictEqual(posts().length, 0);
        assert.ok(w.last().includes('Choose where the post should go'));
        answer = [422, { error: 'This picture is not one of this site\'s uploads', code: 'media_not_this_site' }];
        await w.ctl.create({ title: 'T', caption: 'x', platforms: ['facebook'] }, false);
        assert.ok(w.last().includes('not one of this site') && w.ctl.state.compose.open, 'the form stays open with the server\'s sentence');
        answer = [201, post({ id: 'n2', state: 'draft', view: 'drafts' })];
        await w.ctl.create({ title: 'T', caption: 'x', platforms: ['facebook'] }, false);
        assert.deepStrictEqual(posts()[1].body, { title: 'T', caption: 'x', platforms: ['facebook'], send: false });
        assert.strictEqual(w.ctl.state.flash, 'Saved as a draft.');
        assert.strictEqual(w.ctl.state.view, 'drafts');
    });

    await test('a picture is on the server before it is shown, and only this site\'s uploads are taken', async () => {
        for (const [answer, ok] of [[[200, { url: '/uploads/a.jpg' }], true], [[200, { url: 'https://evil.example/a.jpg' }], false],
            [[200, { url: '/pages/x.html' }], false], [[413, { error: 'That file is too large' }], false]]) {
            const f = (url, o) => (url === '/api/upload' ? resp(answer[0], answer[1]) : url.includes('/integrations') ? resp(200, { accounts: [] }) : resp(200, list([], 'team')));
            const soc = load(f);
            const ctl = soc.createController(soc.socBackend(f), () => {});
            await ctl.load(false);
            await ctl.openCompose('');
            await ctl.upload({ name: 'a.jpg', type: 'image/jpeg' }).catch(() => {});
            if (ok) assert.deepStrictEqual(JSON.parse(JSON.stringify(ctl.state.compose.media)), { url: '/uploads/a.jpg', kind: 'image' });
            else { assert.ok(!ctl.state.compose.media, JSON.stringify(answer)); assert.ok(ctl.state.compose.uploadFail); }
        }
    });

    await test('moving a date sends the moment and the person\'s time zone, and needs a person', async () => {
        const moved = post({ scheduled_at: at(23, 9) });
        let done = false;
        const w = calWorld({ [LIST]: () => [200, list([done ? moved : post()])], 'POST /api/biz/v1/soc/posts/p1/schedule': () => { done = true; return [200, moved]; }, [INTEG]: [200, { accounts: [] }] });
        await w.ctl.load(false);
        assert.ok(w.soc.cardHtml(w.ctl.state.cards[0], {}).includes('Set a date'));
        w.ctl.openForm('p1', 'schedule');
        assert.ok(w.last().includes('data-jbs-form="schedule"') && w.last().includes('type="date"'));
        await w.ctl.act('p1', 'schedule', { when: w.soc.toIso('2026-12-23', '09:00') });
        const b = w.calls.find((c) => c.url.endsWith('/schedule')).body;
        assert.strictEqual(b.scheduled_at, new Date(2026, 11, 23, 9, 0).toISOString().replace('.000Z', 'Z'));
        assert.ok(w.soc.cardHtml(w.ctl.state.cards[0], {}).includes('Change the date'));
        assert.strictEqual(w.soc.toIso('2026-13-45', 'xx'), null);
        const agent = w.soc.normalizeCard(post({ you: { role: 'agent', can_approve: false, can_edit: true } }));
        assert.ok(!w.soc.cardHtml(agent, {}).includes('data-jbs-verb="schedule"'));
        const out = w.soc.normalizeCard(post({ state: 'published', effective_state: 'published', view: 'published', you: { role: 'owner', can_approve: false, can_edit: false } }));
        assert.ok(!w.soc.cardHtml(out, {}).includes('data-jbs-verb="schedule"'), 'a post that went out cannot be moved');
    });

    await test('customer view vs manager view: the customer never sees Edit the words, Change the picture, Send to a customer', async () => {
        const VERBS = ['edit', 'picture', 'share'], KEEP = ['approve', 'changes', 'comment', 'reject', 'withdraw'];
        const has = (html, v) => html.includes('data-jbs-verb="' + v + '"');
        const w = world({ [LIST]: [200, list([post()])] });
        ['owner', 'delegate'].forEach((role) => {
            const c = w.soc.normalizeCard(post({ you: { role, can_approve: true, can_edit: true } }));
            const html = w.soc.cardHtml(c, {});
            VERBS.forEach((v) => assert.ok(!has(html, v), role + ' must not see ' + v));
            assert.ok(!html.includes('Edit the words') && !html.includes('Change the picture') && !html.includes('Send to a customer'), role + ' sees none of the three labels');
            KEEP.forEach((v) => assert.ok(has(html, v), role + ' keeps ' + v));
            assert.ok(html.includes('Notes and history'), role + ' keeps Notes and history');
        });
        const m = w.soc.normalizeCard(post({ you: { role: 'team', can_approve: false, can_edit: true } }));
        const mh = w.soc.cardHtml(m, {});
        VERBS.forEach((v) => assert.ok(has(mh, v), 'the manager keeps ' + v));
        ['changes', 'comment', 'withdraw'].forEach((v) => assert.ok(has(mh, v), 'the manager keeps ' + v));
    });

    await test('Edit the words: the shown platform\'s own text, else the shared caption, sent with the version', async () => {
        const edited = post({ current_version: 3 });
        const mgr = { you: { role: 'team', can_approve: false, can_edit: true } };
        const w = world({ [LIST]: [200, list([post(mgr)], 'team')], 'POST /api/biz/v1/soc/posts/p1/edit': [200, edited] });
        await w.ctl.load(false);
        assert.ok(w.last().includes('data-jbs-verb="edit"') && w.last().includes('data-jbs-verb="picture"'));
        w.ctl.openForm('p1', 'edit');
        assert.ok(w.last().includes('data-jbs-form="edit"') && w.last().includes('Stay warm this winter.'), 'the form starts with the words on screen');
        await w.ctl.act('p1', 'edit', { words: 'Warmer words' });
        assert.deepStrictEqual(w.calls.find((c) => c.url.endsWith('/edit')).body, { version: 2, caption: 'Warmer words' });
        w.ctl.setPlatform('p1', 'instagram');
        w.ctl.openForm('p1', 'edit');
        assert.ok(w.last().includes('The words for Instagram') && w.last().includes('IG words'));
        w.ctl.state.cards[0].version = 3;
        await w.ctl.act('p1', 'edit', { words: 'New IG words' });
        const b = w.calls.filter((c) => c.url.endsWith('/edit'))[1].body;
        assert.deepStrictEqual(b, { version: 3, per_platform: { instagram: { raw_text: 'New IG words' } } });
        const pub = w.soc.normalizeCard(post({ state: 'published', effective_state: 'published', view: 'published', you: { role: 'owner', can_approve: false, can_edit: false } }));
        assert.ok(!w.soc.cardHtml(pub, {}).includes('data-jbs-verb="edit"'), 'a post that went out is not edited');
        const agent = w.soc.normalizeCard(post({ you: { role: 'agent', can_approve: false, can_edit: true } }));
        assert.ok(!w.soc.cardHtml(agent, {}).includes('data-jbs-verb="edit"'));
    });

    await test('Change the picture: ask for a new or changed one with notes, or upload one that replaces it', async () => {
        const w = world({ [LIST]: [200, list([post()])],
            'POST /api/biz/v1/soc/posts/p1/image-request': [200, post({ state: 'changes_requested', effective_state: 'changes_requested', view: 'changes' })],
            'POST /api/upload': [200, { url: '/uploads/new.jpg' }],
            'POST /api/biz/v1/soc/posts/p1/media': [200, post({ current_version: 3 })] });
        await w.ctl.load(false);
        w.ctl.openForm('p1', 'picture');
        assert.ok(w.last().includes('data-jbs-form="picture"') && w.last().includes('value="regenerate"') && w.last().includes('data-jbs-card-file="p1"'));
        await w.ctl.act('p1', 'picture', { mode: 'regenerate', notes: 'Brighter, finished attic' });
        assert.deepStrictEqual(w.calls.find((c) => c.url.endsWith('/image-request')).body, { version: 2, mode: 'regenerate', notes: 'Brighter, finished attic' });
        await w.ctl.replacePicture('p1', { name: 'new.jpg', type: 'image/jpeg' });
        const up = w.calls.findIndex((c) => c.url === '/api/upload'), md = w.calls.findIndex((c) => c.url.endsWith('/media'));
        assert.ok(up >= 0 && md > up, 'the picture is on the server before it is attached');
        assert.deepStrictEqual(w.calls[md].body, { version: 2, url: '/uploads/new.jpg', kind: 'image', made_how: 'upload', replace_index: 0 });
        assert.ok(w.ctl.state.ui.p1.notice.includes('new picture'));
    });

    await test('a date can carry a note for the team', async () => {
        const w = world({ [LIST]: [200, list([post()])], 'POST /api/biz/v1/soc/posts/p1/schedule': [200, post()] });
        await w.ctl.load(false);
        w.ctl.openForm('p1', 'schedule');
        assert.ok(w.last().includes('name="note"'));
        await w.ctl.act('p1', 'schedule', { when: '2026-12-23T17:00:00Z', note: 'Before the open house' });
        const b = w.calls.find((c) => c.url.endsWith('/schedule')).body;
        assert.strictEqual(b.note, 'Before the open house');
        assert.strictEqual(b.scheduled_at, '2026-12-23T17:00:00Z');
    });

    await test('lifecycle: turn down needs a reason; undo my approval; take out and put back', async () => {
        const approvedMine = post({ state: 'approved', effective_state: 'approved', view: 'approved', approvals: [{ by: 'clerk:user_x', version: 2 }], you: { role: 'owner', can_approve: false, can_edit: true } });
        const w = world({ [LIST]: [200, list([post(), approvedMine])],
            'POST /api/biz/v1/soc/posts/p1/reject': [200, post({ state: 'rejected', effective_state: 'rejected', view: 'closed' })],
            'POST /api/biz/v1/soc/posts/p1/unapprove': [200, post()],
            'POST /api/biz/v1/soc/posts/p1/withdraw': [200, post({ state: 'withdrawn', effective_state: 'withdrawn', view: 'closed' })],
            'POST /api/biz/v1/soc/posts/p1/restore': [200, post({ state: 'draft', effective_state: 'draft', view: 'drafts' })] });
        await w.ctl.load(false);
        const html = w.soc.cardHtml(w.ctl.state.cards[0], {});
        assert.ok(html.includes('data-jbs-verb="reject"') && html.includes('data-jbs-verb="withdraw"') && !html.includes('data-jbs-verb="share"'), 'a customer is not offered Send to a customer');
        assert.ok(w.soc.cardHtml(w.ctl.state.cards[1], {}).includes('data-jbs-verb="unapprove"'), 'the person who approved can take it back');
        const other = w.soc.annotate(w.soc.normalizeCard(approvedMine), 'clerk:someone_else', {});
        assert.ok(!w.soc.cardHtml(other, {}).includes('data-jbs-verb="unapprove"'), 'nobody else is offered the undo');
        w.ctl.openForm('p1', 'reject');
        assert.ok(w.last().includes('data-jbs-form="reject"') && w.last().includes('required'));
        await w.ctl.act('p1', 'reject', { reason: 'No prices in posts' });
        assert.deepStrictEqual(w.calls.find((c) => c.url.endsWith('/reject')).body, { version: 2, reason: 'No prices in posts' });
        await w.ctl.act('p1', 'unapprove'); await w.ctl.act('p1', 'withdraw'); await w.ctl.act('p1', 'restore');
        for (const v of ['unapprove', 'withdraw', 'restore']) assert.ok(w.calls.some((c) => c.method === 'POST' && c.url.endsWith('/' + v)), v);
        const wd = w.soc.normalizeCard(post({ state: 'withdrawn', effective_state: 'withdrawn', view: 'closed', you: { role: 'team', can_approve: false, can_edit: false } }));
        assert.ok(w.soc.cardHtml(wd, {}).includes('data-jbs-verb="restore"'));
        const fc = w.soc.annotate(w.soc.normalizeCard(post({ state: 'approved', effective_state: 'approved', view: 'approved', you: { role: 'team', can_approve: false, can_edit: true } })), null, { after_approve: 'final_click' });
        assert.ok(w.soc.cardHtml(fc, {}).includes('data-jbs-verb="release"'), 'final click is offered only when the business uses it');
        const nofc = w.soc.annotate(w.soc.normalizeCard(post({ state: 'approved', effective_state: 'approved', view: 'approved', you: { role: 'team', can_approve: false, can_edit: true } })), null, { after_approve: 'postiz_draft' });
        assert.ok(!w.soc.cardHtml(nofc, {}).includes('data-jbs-verb="release"'));
    });

    await test('every post in every state is offered Reuse, Repost and Remix; limits are said in one plain sentence', async () => {
        const w0 = world({});
        const states = ['draft', 'awaiting_approval', 'approved', 'expired', 'withdrawn', 'rejected', 'published', 'failed'];
        for (const st of states) {
            const c = w0.soc.normalizeCard(post({ state: st, effective_state: st, view: 'all', you: { role: 'team', can_approve: false, can_edit: false } }));
            const html = w0.soc.cardHtml(c, {});
            for (const v of ['reuse', 'repost', 'remix']) assert.ok(html.includes('data-jbs-verb="' + v + '"'), st + ' offers ' + v);
            const pending = ['draft', 'awaiting_approval', 'approved', 'expired'].includes(st);
            assert.strictEqual(html.includes('data-jbs-why'), !pending && st !== 'withdrawn' ? true : st === 'withdrawn', st + ' says why its date cannot change');
            if (pending) assert.ok(html.includes('data-jbs-verb="schedule"') && html.includes('data-jbs-verb="withdraw"'), st + ' keeps date + take-out');
        }
        // negative control: a read-only (agent / view-only) card gets none of them
        const ro = w0.soc.normalizeCard(post({ you: { role: 'agent', can_approve: false, can_edit: false } }));
        assert.ok(!w0.soc.cardHtml(ro, {}).includes('data-jbs-verb="reuse"'));
    });

    await test('reuse, repost and remix call the server copy route and never touch the browser', async () => {
        const made = post({ id: 'p9', state: 'draft', effective_state: 'draft', view: 'drafts' });
        const w = world({ [LIST]: [200, list([post({ state: 'published', effective_state: 'published', view: 'published' })])],
            'POST /api/biz/v1/soc/posts/p1/reuse': [201, made] });
        await w.ctl.load(false);
        await w.ctl.act('p1', 'reuse');
        await w.ctl.act('p1', 'remix', { notes: 'warmer' });
        w.ctl.openForm('p1', 'repost');
        assert.ok(w.last().includes('data-jbs-form="repost"'));
        await w.ctl.act('p1', 'repost', { when: '2099-01-02T17:00:00Z' });
        const bodies = w.calls.filter((c) => c.url.endsWith('/reuse')).map((c) => c.body);
        assert.strictEqual(bodies.length, 3);
        assert.ok(bodies.every((b) => b.version === 2), 'every copy names the version the person was looking at');
        assert.strictEqual(bodies[0].mode, 'reuse');
        assert.deepStrictEqual([bodies[1].mode, bodies[1].notes], ['remix', 'warmer']);
        assert.deepStrictEqual([bodies[2].mode, bodies[2].scheduled_at], ['repost', '2099-01-02T17:00:00Z']);
    });

    await test('Repost / schedule refuse a time the clocks skip or repeat, keep what was typed, and never shift it silently', async () => {
        const prev = process.env.TZ; process.env.TZ = 'America/Toronto';
        try {
            const w = world({ [LIST]: [200, list([post()])] });
            assert.ok(/does not exist/.test(w.soc.momentProblem('2030-03-10', '02:30')), 'spring gap');
            assert.ok(/happens twice/.test(w.soc.momentProblem('2030-11-03', '01:30')), 'autumn repeat');
            assert.strictEqual(w.soc.momentProblem('2030-03-10', '03:30'), null);
            assert.strictEqual(w.soc.momentProblem('2030-06-10', '02:30'), null, 'negative: an ordinary day is fine');
            await w.ctl.load(false);
            w.ctl.openForm('p1', 'repost');
            w.ctl.formFail('p1', 'That time does not exist on that day because the clocks change. Pick another time.', { date: '2030-03-10', time: '02:30' });
            assert.ok(w.last().includes('value="2030-03-10"') && w.last().includes('value="02:30"') && w.last().includes('does not exist'), 'typed input kept, reason shown');
        } finally { if (prev === undefined) delete process.env.TZ; else process.env.TZ = prev; }
    });

    await test('a copy of a post that changed since it was opened is refused with the refresh guidance, nothing added', async () => {
        let fresh = false;
        const w = world({ [LIST]: () => [200, list([post({ current_version: fresh ? 3 : 2 })])],
            'POST /api/biz/v1/soc/posts/p1/reuse': () => [409, { code: 'stale_version', error: 'This post changed since you opened it. Reload to see the new version.', current_version: 3 }] });
        await w.ctl.load(false);
        fresh = true;
        await w.ctl.act('p1', 'reuse');
        assert.strictEqual(w.calls.find((c) => c.url.endsWith('/reuse')).body.version, 2, 'sent the viewed version');
        assert.ok(w.last().includes('This post changed while you were looking at it'), 'refresh guidance shown');
        assert.strictEqual(w.ctl.state.cards.length, 1, 'no card added');
        assert.strictEqual(w.ctl.state.cards[0].version, 3, 'the newest version was reloaded');
    });

    const SER = (o) => Object.assign({ id: 's1', title: 'Winter special', state: 'active', cadence: 'weekly', pick: 'random', window_days: null,
        time_from: '09:00', time_to: '12:00', tz: 'UTC', ends_on: null, approved: true, approved_by: 'clerk:o', next_at: '2026-12-18T10:00:00Z',
        next: { post: 'n1', state: 'approved', scheduled_at: '2026-12-18T10:00:00Z' }, skip_next: false, rerolls: 0, last_posted: [{ post: 'o1', at: '2026-12-11T10:00:00Z' }],
        posted_count: 1, same_in_a_row: 1, warning: null, platforms: ['facebook'], source_post: 'p1', source_version: 4, caption: 'Stay warm',
        preview: { caption: 'Stay warm this winter. Full words, not an excerpt.', hashtags: ['#Insulation'], link: null, per_platform: { facebook: { raw_text: 'FB words in full' } }, media: [{ src: '/uploads/a.jpg' }], platforms: ['facebook'], content_hash: 'h'.repeat(64) }, window: { start: '2026-12-16', end: '2026-12-22' } }, o || {});
    const SL = (items) => ({ series: items, counts: { active: items.filter((x) => x.state === 'active').length, paused: items.filter((x) => x.state === 'paused').length, ended: 0, too_repetitive: items.filter((x) => x.warning).length }, sort: 'next' });
    const SERIES_URL = 'GET /api/biz/v1/soc/series?sort=next';

    await test('Repeat: every post can be made to repeat; the form says how often, which range, what time, until when', async () => {
        const w = world({ [LIST]: [200, list([post()])], 'POST /api/biz/v1/soc/series': [201, SER()], [SERIES_URL]: [200, SL([SER()])] });
        await w.ctl.load(false);
        assert.ok(w.soc.cardHtml(w.ctl.state.cards[0], {}).includes('data-jbs-verb="repeat"'));
        w.ctl.openForm('p1', 'repeat');
        for (const f of ['name="cadence"', 'name="window_days"', 'name="time_from"', 'name="time_to"', 'name="ends_on"']) assert.ok(w.last().includes(f), f);
        await w.ctl.makeSeries('p1', { cadence: 'range', window_days: 10, time_from: '08:00', time_to: '10:00', ends_on: '2027-01-31' });
        const b = w.calls.find((c) => c.method === 'POST' && c.url.endsWith('/series')).body;
        assert.deepStrictEqual([b.post_id, b.cadence, b.window_days, b.ends_on], ['p1', 'range', 10, '2027-01-31']);
        assert.strictEqual(b.version, 2, 'the repeat copies the version the person was looking at');
        const ro = w.soc.normalizeCard(post({ you: { role: 'agent', can_approve: false, can_edit: false } }));
        assert.ok(!w.soc.cardHtml(ro, {}).includes('data-jbs-verb="repeat"'), 'negative: read-only gets none');
    });

    await test('Repeating page: organised by next date / status / platform, with next date, last posted and a too-repetitive warning', async () => {
        const items = [SER(), SER({ id: 's2', title: 'Spring', state: 'paused', next_at: null, next: null, platforms: ['instagram'], warning: 'This repeat has gone out 3 times in a row with the same words. Remix the next one, or pause it.', same_in_a_row: 3, approved: false })];
        const w = world({ [LIST]: [200, list([post()])], [SERIES_URL]: [200, SL(items)], 'GET /api/biz/v1/soc/series?sort=platform': [200, SL(items)], 'GET /api/biz/v1/soc/series?sort=status': [200, SL(items)] });
        await w.ctl.load(false);
        await w.ctl.setMode('repeating');
        const h = w.soc.bodyHtml(w.ctl.state);
        assert.ok(h.includes('Winter special') && h.includes('Spring') && h.includes('Next:') && h.includes('Last posted:'));
        assert.ok(h.includes('Once a week, on a random day between 09:00 and 12:00, until stopped'));
        assert.ok(h.includes('same words') && h.includes('Paused. Nothing is queued.') && h.includes('Needs the owner'));
        await w.ctl.seriesSort('platform');
        assert.ok(w.soc.bodyHtml(w.ctl.state).includes('class="jbs-sgroup">Facebook') && w.soc.bodyHtml(w.ctl.state).includes('class="jbs-sgroup">Instagram'));
        await w.ctl.seriesSort('status');
        assert.ok(w.soc.bodyHtml(w.ctl.state).includes('class="jbs-sgroup">Running') && w.soc.bodyHtml(w.ctl.state).includes('class="jbs-sgroup">Paused'));
        w.ctl.state.role = 'agent'; w.ctl.state.series.sel = {};
        assert.ok(!w.soc.bodyHtml(w.ctl.state).includes('data-jbs-sact="pause"'), 'negative: an agent gets no controls');
    });

    await test('Repeating page: every control calls its own server route', async () => {
        const ok = (b) => [200, b || SER()];
        const base = '/api/biz/v1/soc/series/s1/';
        const w = world({ [LIST]: [200, list([post()])], [SERIES_URL]: [200, SL([SER()])],
            ['POST ' + base + 'state']: ok(), ['POST ' + base + 'skip-next']: ok(), ['POST ' + base + 'reroll']: ok(), ['POST ' + base + 'remix-next']: ok(),
            ['POST ' + base + 'approve']: ok(), ['POST ' + base + 'update']: ok(), 'POST /api/biz/v1/soc/posts/p1/reuse': [201, post({ id: 'p9' })],
            'POST /api/biz/v1/soc/series/bulk': [200, { results: [{ id: 's1', ok: true }], changed: 1 }], 'POST /api/biz/v1/soc/series/tick': [200, { opened: 0, errors: [], partial: false }] });
        await w.ctl.load(false); await w.ctl.setMode('repeating');
        assert.ok(w.calls.some((c) => c.method === 'POST' && c.url.endsWith('/series/tick')), 'opening the page asks the server to open due windows (a deliberate write)');
        const call = (end, i) => w.calls.filter((c) => c.method === 'POST' && c.url.endsWith(end))[i || 0];
        await w.ctl.seriesAct('s1', 'pause'); assert.deepStrictEqual(call('/state', 0).body, { state: 'paused' });
        await w.ctl.seriesAct('s1', 'resume'); assert.deepStrictEqual(call('/state', 1).body, { state: 'active' });
        await w.ctl.seriesAct('s1', 'off'); assert.deepStrictEqual(call('/state', 2).body, { state: 'ended' });
        await w.ctl.seriesAct('s1', 'skip'); assert.ok(call('/skip-next'));
        await w.ctl.seriesAct('s1', 'reroll'); assert.deepStrictEqual(call('/reroll', 0).body, {});
        await w.ctl.seriesAct('s1', 'date', { when: '2026-12-20T10:00:00Z' }); assert.strictEqual(call('/reroll', 1).body.scheduled_at, '2026-12-20T10:00:00Z');
        await w.ctl.seriesAct('s1', 'remixnext'); assert.ok(call('/remix-next'));
        await w.ctl.seriesAct('s1', 'approve');
        assert.ok(!call('/approve'), 'the first tap only shows the whole preview');
        const pv = w.soc.bodyHtml(w.ctl.state);
        assert.ok(pv.includes('Full words, not an excerpt.') && pv.includes('FB words in full') && pv.includes('/uploads/a.jpg') && pv.includes('#Insulation'), 'whole, per-platform, with pictures');
        await w.ctl.seriesAct('s1', 'approvego');
        assert.deepStrictEqual(call('/approve').body, { content_hash: 'h'.repeat(64) });
        await w.ctl.seriesAct('s1', 'update', { body: { cadence: 'monthly' } }); assert.strictEqual(call('/update').body.cadence, 'monthly');
        await w.ctl.seriesAct('s1', 'copy-reuse'); await w.ctl.seriesAct('s1', 'copy-remix');
        await w.ctl.seriesAct('s1', 'repost', { when: '2099-01-01T10:00:00Z' });
        assert.deepStrictEqual(w.calls.filter((c) => c.url.endsWith('/posts/p1/reuse')).map((c) => c.body.mode), ['reuse', 'remix', 'repost']);
        assert.ok(w.calls.filter((c) => c.url.endsWith('/posts/p1/reuse')).every((c) => c.body.version === 4), 'copies from a repeat name the source post version it showed');
        w.ctl.seriesSelect('s1', true);
        await w.ctl.seriesBulk('pause');
        assert.deepStrictEqual(call('/bulk').body, { ids: ['s1'], action: 'pause' });
        const n0 = w.calls.length; await w.ctl.seriesBulk('off');
        assert.strictEqual(w.calls.length, n0, 'negative: nothing selected, nothing sent');
    });

    await test('Repeating page: a date the clocks skip is refused with the typed input kept; a partial tick is said plainly', async () => {
        const prev = process.env.TZ; process.env.TZ = 'America/Toronto';
        try {
            const w = world({ [LIST]: [200, list([post()])], [SERIES_URL]: [200, SL([SER()])], 'POST /api/biz/v1/soc/series/tick': [200, { opened: 0, errors: [{ series: 's1', error: 'x' }], partial: true }] });
            await w.ctl.load(false); await w.ctl.setMode('repeating');
            assert.ok(w.soc.bodyHtml(w.ctl.state).includes('could not open their next window'), 'partial tick reported');
            await w.ctl.seriesAct('s1', 'datebox');
            w.ctl.seriesFail('s1', w.soc.momentProblem('2030-03-10', '02:30'), { date: '2030-03-10', time: '02:30' });
            const h = w.soc.bodyHtml(w.ctl.state);
            assert.ok(h.includes('does not exist') && h.includes('value="2030-03-10"') && h.includes('value="02:30"'));
        } finally { if (prev === undefined) delete process.env.TZ; else process.env.TZ = prev; }
    });

    await test('Repeating page: a repeat whose post moved on explains it and offers no copy of unseen words', async () => {
        const w = world({ [LIST]: [200, list([post()])], [SERIES_URL]: [200, SL([SER({ source_changed: true, source_version: 1, source_current: 2 })])], 'POST /api/biz/v1/soc/series/tick': [200, { opened: 0, errors: [], partial: false }] });
        await w.ctl.load(false); await w.ctl.setMode('repeating');
        const h = w.soc.bodyHtml(w.ctl.state);
        assert.ok(h.includes('was edited after the repeat was made') && h.includes('version 1'));
        assert.ok(!h.includes('data-jbs-sact="copy-reuse"') && !h.includes('data-jbs-sact="copy-remix"') && !h.includes('data-jbs-sact="copy-repost"'));
        const w2 = world({ [LIST]: [200, list([post()])], [SERIES_URL]: [200, SL([SER({ source_changed: false, source_version: 1 })])], 'POST /api/biz/v1/soc/series/tick': [200, { opened: 0, errors: [], partial: false }] });
        await w2.ctl.load(false); await w2.ctl.setMode('repeating');
        assert.ok(w2.soc.bodyHtml(w2.ctl.state).includes('data-jbs-sact="copy-reuse"'), 'an unchanged post still offers the copies');
    });

    await test('approve all shown: one approval per post with its own version; partial success is said', async () => {
        const p2 = post({ id: 'p2', current_version: 7 });
        const w = world({ [LIST]: [200, list([post(), p2])],
            'POST /api/biz/v1/soc/posts/approve-bulk': [200, { results: [{ id: 'p1', ok: true }, { id: 'p2', ok: false, code: 'stale_version' }], approved: 1 }] });
        await w.ctl.load(false);
        assert.ok(w.last().includes('data-jbs-bulk="1"') && w.last().includes('Approve all 2 shown'));
        await w.ctl.bulkApprove();
        assert.deepStrictEqual(w.calls.find((c) => c.url.endsWith('/approve-bulk')).body, { items: [{ id: 'p1', version: 2 }, { id: 'p2', version: 7 }] });
        assert.ok(w.ctl.state.bulkNote.includes('1 approved') && w.ctl.state.bulkNote.includes('1 could not'));
    });

    await test('notes and history carry the advisory checks and the customer review links', async () => {
        const w = world({ [LIST]: [200, list([post()])], 'GET /api/biz/v1/soc/posts/p1': [200, { requests: [], comments: [] }],
            'GET /api/biz/v1/soc/checks/p1': [200, { checks: [{ platform: 'instagram', check: 'hashtags', level: 'info', says: '3 to 8 hashtags read best' }], advisory: true }],
            'GET /api/review-links?post_id=p1': [200, { links: [{ token_id: 'rl_1', status: 'active', stage: 'approved', expires_at: '2026-12-30T00:00:00Z' }] }] });
        await w.ctl.load(false);
        await w.ctl.openThread('p1');
        const html = w.soc.cardHtml(w.ctl.state.cards[0], w.ctl.state.ui.p1);
        assert.ok(html.includes('3 to 8 hashtags read best') && html.includes('Customer approved'));
        assert.ok(!html.includes('rl_1'), 'a token id is never shown');
    });

    await test('send to a customer mints a review link for this post and shows it once; pause all needs the owner', async () => {
        const w = world({ [LIST]: [200, list([post()])],
            'POST /api/review-links': [201, { token: 'T', token_id: 'rl_1', post_id: 'p1', link_path: '/review#t=T', expires_at: '2026-12-30T00:00:00Z' }],
            'GET /api/biz/v1/soc/settings': [200, { pause_all: false, record_version: 4 }],
            'PUT /api/biz/v1/soc/settings': [200, { pause_all: true }] });
        await w.ctl.load(false);
        w.ctl.openForm('p1', 'share');
        await w.ctl.mintShare('p1');
        const b = w.calls.find((c) => c.url === '/api/review-links').body;
        assert.strictEqual(b.post_id, 'p1'); assert.strictEqual(b.media_url, '/uploads/a.jpg');
        assert.strictEqual(b.captions.instagram, 'IG words\n\n#Insulation');
        assert.strictEqual(b.captions.facebook, 'Stay warm this winter.\n\n#Insulation');
        assert.ok(w.soc.cardHtml(w.ctl.state.cards[0], w.ctl.state.ui.p1).includes('/review#t=T'));
        w.ctl.closeForm('p1');
        assert.strictEqual(w.ctl.state.ui.p1.shared, null, 'the link is not kept once closed');
        await w.ctl.togglePause();
        assert.deepStrictEqual(w.calls.find((c) => c.method === 'PUT').body, { pause_all: true, record_version: 4 });
        const team = w.soc.headHtml(Object.assign({}, w.ctl.state, { role: 'team' }), 'page');
        assert.ok(!team.includes('data-jbs-pause'), 'only the owner pauses posting');
    });

    await test('the owner switches approved posts to go to Postiz as drafts, and back off', async () => {
        const w = world({ [LIST]: [200, Object.assign(list([post()]), { settings: { publisher_mode: 'off', pause_all: false } })],
            'GET /api/biz/v1/soc/settings': [200, { publisher_mode: 'off', record_version: 7 }],
            'PUT /api/biz/v1/soc/settings': [200, { publisher_mode: 'dry_run' }] });
        await w.ctl.load(false);
        const head = w.soc.headHtml(w.ctl.state, 'page');
        assert.ok(head.includes('data-jbs-practice') && head.includes('Send approved posts to Postiz as drafts'));
        await w.ctl.togglePractice();
        assert.deepStrictEqual(w.calls.find((c) => c.method === 'PUT').body, { publisher_mode: 'dry_run', record_version: 7 });
        const team = w.soc.headHtml(Object.assign({}, w.ctl.state, { role: 'team' }), 'page');
        assert.ok(!team.includes('data-jbs-practice'), 'only the owner sends posts to Postiz');
        const agent = w.soc.headHtml(Object.assign({}, w.ctl.state, { role: 'agent' }), 'page');
        assert.ok(!agent.includes('data-jbs-practice'), 'the agent never switches it');
    });

    await test('390px: the toolbar (Pause all posting, Postiz, New post) wraps instead of running off the left edge', async () => {
        const w = world({ [LIST]: [200, list([post()])] });
        const css = [].concat(w.soc.CSS).join('');
        const rule = (css.match(/\.jbs-sync\{[^}]*\}/) || [''])[0];
        assert.ok(/flex-wrap:wrap/.test(rule), 'the toolbar row wraps on a phone: ' + rule);
        assert.ok(/max-width:100%/.test(rule) && /min-width:0/.test(rule), 'the toolbar never grows past its column');
        assert.ok(/\.jbs-sync \.jbs-btn\{[^}]*white-space:normal/.test(css), 'a long toolbar label may wrap inside its button');
    });

    await test('GPT-1 pause: the button promises a target state and a stale click never flips the other way', async () => {
        const w = world({ [LIST]: [200, Object.assign(list([post()]), { settings: { pause_all: false } })],
            'GET /api/biz/v1/soc/settings': [200, { pause_all: true, record_version: 9 }],
            'PUT /api/biz/v1/soc/settings': [200, { pause_all: true }] });
        await w.ctl.load(false);
        const head = w.soc.headHtml(w.ctl.state, 'page');
        assert.ok(/data-jbs-pause="pause"/.test(head) && head.includes('Pause all posting'));
        // the page showed "Pause all posting", but posting was already paused elsewhere: the click must not resume it
        await w.ctl.togglePause('pause');
        assert.ok(!w.calls.some((c) => c.method === 'PUT'), 'already paused: nothing is written');
        const r = world({ [LIST]: [200, Object.assign(list([post()]), { settings: { pause_all: true } })],
            'GET /api/biz/v1/soc/settings': [200, { pause_all: false, record_version: 9 }],
            'PUT /api/biz/v1/soc/settings': [200, { pause_all: false }] });
        await r.ctl.load(false);
        assert.ok(/data-jbs-pause="resume"/.test(r.soc.headHtml(r.ctl.state, 'page')));
        await r.ctl.togglePause('resume');
        assert.ok(!r.calls.some((c) => c.method === 'PUT'), 'a stale Resume click does not pause');
    });

    await test('GPT-2 a Postiz draft is not called Scheduled, and the practice message says only what happened', async () => {
        const w = world({ [LIST]: [200, list([post({ effective_state: 'in_postiz', state: 'in_postiz', view: 'scheduled' })])] });
        await w.ctl.load(false);
        const html = w.last();
        assert.ok(html.includes('Draft in Postiz'), 'labelled by what it is');
        assert.ok(!/jbs-pill[^>]*>Scheduled</.test(html), 'not Scheduled');
        for (const [dp, say, not] of [[false, 'not switched on', 'now go to Postiz as drafts'], [true, 'now go to Postiz as drafts', 'not switched on']]) {
            const x = world({ [LIST]: [200, Object.assign(list([post()]), { settings: { publisher_mode: 'off' } })],
                'GET /api/biz/v1/soc/settings': [200, { publisher_mode: 'off', record_version: 1 }],
                'PUT /api/biz/v1/soc/settings': [200, { publisher_mode: 'dry_run' }] });
            await x.ctl.load(false);
            x.respond && x.respond();
            x.ctl.state.settings = { publisher_mode: 'dry_run', draft_push: dp };
            const banner = x.soc.listHtml({ view: 'all', cards: x.ctl.state.cards, counts: {}, ui: {}, loaded: true, settings: x.ctl.state.settings });
            assert.ok(banner.includes(dp ? 'go to Postiz as drafts' : 'nothing is sent to Postiz'), banner.slice(0, 300));
            assert.ok(!banner.includes(not));
        }
    });

    await test('a Postiz draft with a target date makes no delivery promise', async () => {
        const soc = load();
        const dated = post({ state: 'in_postiz', effective_state: 'in_postiz', view: 'scheduled',
            scheduled_at: '2099-01-05T10:00:00Z', postiz: { mode: 'draft' } });
        const html = soc.cardHtml(soc.normalizeCard(dated), {});
        assert.ok(html.includes('Draft in Postiz') && html.includes('Planned for'));
        assert.ok(!html.includes('Goes out'));
        const scheduled = soc.cardHtml(soc.normalizeCard({ ...dated, effective_state: 'scheduled' }), {});
        assert.ok(scheduled.includes('Goes out'), 'a scheduled post keeps its confirmed date label');
    });

    await test('review text includes the visible tags with per-platform overrides and explicit opt-outs', async () => {
        const entry = post();
        entry.content.platforms = ['facebook', 'instagram', 'linkedin'];
        entry.content.hashtags = ['example', '#shared'];
        entry.content.per_platform = { instagram: { hook: 'First', copy: 'Second', hashtags: ['#photo'] },
            linkedin: { raw_text: 'No tags', hashtags: [] } };
        const w = world({ [LIST]: [200, list([entry])],
            'POST /api/review-links': [201, { link_path: '/review#t=T' }] });
        await w.ctl.load(false);
        w.ctl.openForm('p1', 'share');
        await w.ctl.mintShare('p1');
        const b = w.calls.find(c => c.url === '/api/review-links').body;
        assert.strictEqual(b.caption, entry.content.caption);
        assert.deepStrictEqual(b.captions, { facebook: entry.content.caption + '\n\n#example #shared',
            instagram: 'First\n\nSecond\n\n#photo', linkedin: 'No tags' });
    });

    await test('a tagged caption at the character limit preserves Unicode and its fallback', async () => {
        const entry = post();
        entry.content.caption = 'a' + '🎨'.repeat(25000) + 'x'.repeat(24995);
        entry.content.hashtags = ['a'];
        const w = world({ [LIST]: [200, list([entry])],
            'POST /api/review-links': [201, { link_path: '/review#t=T' }] });
        await w.ctl.load(false);
        w.ctl.openForm('p1', 'share');
        await w.ctl.mintShare('p1');
        const b = w.calls.find(c => c.url === '/api/review-links').body;
        assert.strictEqual(Array.from(b.captions.facebook).length, 50000);
        assert.strictEqual(b.captions.facebook, entry.content.caption + '\n\n#a');
        assert.ok(b.caption === entry.content.caption, 'the shared fallback must not split emoji');
        assert.strictEqual(w.ctl.state.ui.p1.shared.note, '', 'the complete caption fits');
    });

    await test('a hashtag that exceeds the review limit is never silently cut', async () => {
        const entry = post();
        entry.content.caption = 'x'.repeat(50000);
        const w = world({ [LIST]: [200, list([entry])] });
        await w.ctl.load(false);
        w.ctl.openForm('p1', 'share');
        await w.ctl.mintShare('p1');
        assert.ok(!w.calls.some(c => c.method === 'POST'));
        assert.ok(w.ctl.state.ui.p1.fail.includes('hashtags'));
    });

    await test('GPT-3 the review link carries every picture, the whole caption and the post version', async () => {
        const long = 'x'.repeat(7000);
        const many = post({ current_version: 5, content: Object.assign({}, post().content, { caption: long,
            media: [{ src: '/uploads/a.jpg', kind: 'image' }, { src: '/uploads/b.jpg', kind: 'image' }] }) });
        const w = world({ [LIST]: [200, list([many])],
            'POST /api/review-links': [201, { token: 'T', token_id: 'rl_1', post_id: 'p1', link_path: '/review#t=T', expires_at: '2026-12-30T00:00:00Z' }] });
        await w.ctl.load(false);
        w.ctl.openForm('p1', 'share');
        await w.ctl.mintShare('p1');
        const b = w.calls.find((c) => c.url === '/api/review-links').body;
        assert.deepStrictEqual(b.media_urls, ['/uploads/a.jpg', '/uploads/b.jpg']);
        assert.strictEqual(b.caption.length, 7000, 'not cut at 5000');
        assert.strictEqual(b.version, 5);
        assert.strictEqual(w.ctl.state.ui.p1.shared.note, '', 'nothing was cut, so nothing is said');
    });

    await test('GPT-4 month view: moving months does not keep the old day selected', async () => {
        const w = calWorld({ [LIST]: [200, list([])], [CAL]: [200, calAnswer({})], [INTEG]: [200, { accounts: [] }] }, { mode: 'calendar' });
        await w.ctl.load(false);
        w.ctl.calSelect('2026-12-18');
        await w.ctl.calMove(1);
        assert.strictEqual(w.ctl.state.cal.sel, '2027-01-01');
        await w.ctl.calMove(-1);
        assert.strictEqual(w.ctl.state.cal.sel, '2026-12-18', 'the current month selects today');
        await w.ctl.calMove(-1);
        assert.strictEqual(w.ctl.state.cal.sel, '2026-11-01');
    });

    await test('GPT-12 a passed date is flagged, can be cleared, and any open post can be dated again', async () => {
        const old = post({ state: 'draft', effective_state: 'draft', view: 'drafts', scheduled_at: '2020-01-01T10:00:00Z' });
        const w = world({ [LIST]: [200, list([old])],
            'POST /api/biz/v1/soc/posts/p1/schedule': [200, Object.assign({}, old, { scheduled_at: null })] });
        await w.ctl.load(false);
        assert.ok(w.last().includes('The date on this post has passed'), 'the passed date is flagged on a dated draft');
        w.ctl.openForm('p1', 'schedule');
        const form = w.soc.cardHtml(w.ctl.state.cards[0], w.ctl.state.ui.p1);
        assert.ok(form.includes('data-jbs-cleardate="p1"') && form.includes('Clear the date'));
        await w.ctl.act('p1', 'cleardate');
        const call = w.calls.find((c) => c.url.endsWith('/posts/p1/schedule'));
        assert.deepStrictEqual(call.body, { clear: true });
    });

    await test('a post with several pictures steps through them', async () => {
        const many = post({ content: Object.assign({}, post().content, { media: [{ src: '/uploads/a.jpg', kind: 'image' }, { src: '/uploads/b.jpg', kind: 'image' }] }) });
        const w = world({ [LIST]: [200, list([many])] });
        await w.ctl.load(false);
        assert.ok(w.last().includes('1 of 2') && w.last().includes('data-jbs-slide="p1"'));
        w.ctl.slide('p1', 1);
        assert.ok(w.last().includes('2 of 2') && w.last().includes('/uploads/b.jpg'));
        w.ctl.slide('p1', 5);
        assert.strictEqual(w.ctl.state.ui.p1.slide, 1, 'never past the last picture');
    });

    for (const [env, role] of [['JBSOC_LIVE_OWNER', 'owner'], ['JBSOC_LIVE_TEAM', 'team']]) {
        if (!process.env[env]) continue;
        await test('LIVE (' + role + '): the real backend\'s list draws, with that person\'s buttons', () => {
            const soc = load();
            const raw = JSON.parse(fs.readFileSync(process.env[env], 'utf8'));
            const n = soc.normalizeList(raw);
            assert.ok(n.cards.length >= 4 && n.role === role, 'role ' + n.role);
            const html = soc.listHtml({ view: 'all', cards: n.cards, counts: n.counts, ui: {}, loaded: true, settings: n.settings });
            for (const c of n.cards) assert.ok(html.includes('data-jbs-card="' + soc.esc(c.id) + '"'));
            const approves = (html.match(/data-jbs-verb="approve"/g) || []).length;
            const expected = raw.posts.filter((p) => p.you && p.you.can_approve).length;
            assert.strictEqual(approves, expected);
            if (role === 'owner') assert.ok(approves >= 1, 'the owner has something to approve');
            if (role === 'team') assert.strictEqual(approves, 0, 'a team login is never offered Approve');
            assert.strictEqual(soc.firstView(n.counts, n.role), role === 'owner' ? 'needs_me' : 'changes');
        });
    }

    await test('a picture that did not go up is offered again, and one tap sends it', async () => {
        for (const id of ['compose', 'p1']) {
            let up = false, uploads = 0, attached = 0, click = null;
            const f = (url) => {
                if (url === '/api/upload') { uploads++; return resp(200, { url: '/uploads/a.jpg' }); }
                if (url.endsWith('/media')) attached++;
                if (url.includes('/integrations')) return resp(200, { accounts: [] });
                return resp(200, id === 'p1' ? list([post()]) : list([], 'team'));
            };
            const soc = load(f);
            const slots = { head: { innerHTML: '' }, compose: { innerHTML: '' }, body: { innerHTML: '' } };
            const doc = { getElementById: () => ({}), activeElement: null, hidden: false, addEventListener() {}, removeEventListener() {} };
            const el = {
                ownerDocument: doc, classList: { add() {} }, innerHTML: '', getAttribute: () => null, setAttribute() {},
                querySelector: (s) => slots[(/data-jbs-slot="(\w+)"/.exec(s) || [])[1]] || null,
                querySelectorAll: () => [], contains: () => true,
                addEventListener: (type, fn) => { if (type === 'click') click = fn; },
            };
            // 413: upload() does not wait and retry it by itself, so it fails at once
            const refused = (url, o) => (url === '/api/upload' && !up ? (uploads++, resp(413, { error: 'too large' })) : f(url, o));
            const real = soc.mount(el, { backend: soc.socBackend(refused) });
            await real.load(false);
            const file = { name: 'a.jpg', type: 'image/jpeg' };
            if (id === 'compose') { await real.openCompose(''); await real.upload(file); } else await real.replacePicture('p1', file);
            const where = id === 'compose' ? slots.compose : slots.body;
            assert.ok(where.innerHTML.includes('data-jbs-retry="' + id + '"'), id + ': no button');
            up = true;
            const button = { dataset: { jbsRetry: id } };
            await click({ target: { closest: (sel) => (sel.split(',').includes('[data-jbs-retry]') ? button : null) }, preventDefault() {} });
            assert.strictEqual(uploads, 2, id + ': the tap sent nothing');
            if (id === 'compose') assert.strictEqual(real.state.compose.media && real.state.compose.media.url, '/uploads/a.jpg');
            else assert.strictEqual(attached, 1, 'the picture was not put on the post');
            assert.ok(!where.innerHTML.includes('data-jbs-retry'), id + ': the button stayed');
        }
    });

    const failed = results.filter((r) => !r[1]);
    console.log('\n' + (results.length - failed.length) + '/' + results.length + ' passed');
    process.exit(failed.length ? 1 : 0);
})();
