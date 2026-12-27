// "Time to post" (jb/v1/social-now.js): what is drawn for each answer of GET /soc/due, and what each button sends.
// Negative controls: hostile text stays text, a foreign picture address is not drawn, an older server draws nothing,
// a copy the browser refused is not called copied, a day in the past is not sent, no browser storage, no fixed colours.
const test = require('node:test');
const assert = require('node:assert');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const SRC = fs.readFileSync(path.join(__dirname, '..', '..', 'jb', 'v1', 'social-now.js'), 'utf8');
const NOW = new Date('2026-12-25T16:00:00Z');

function load(extra) {
    const win = Object.assign({ setTimeout: () => 0, setInterval: () => 0, clearInterval: () => {}, URL, Intl }, extra || {});
    win.window = win;
    vm.runInNewContext(SRC, Object.assign(win, { Date, JSON, Promise, Error, Object, String }));
    return win.jbSocNow;
}
const plat = (over) => Object.assign({ platform: 'facebook', words: 'Hello there', status: 'hand', at: null, reason: null }, over);
const post = (over) => Object.assign({ id: 'p1', title: 'Winter special', version: 2, scheduled_at: '2026-12-25T15:00:00Z', when: 'now', failed: false,
    media: [{ src: '/uploads/a.png', kind: 'image' }], platforms: [plat()], recall: null }, over);
const answer = (over) => Object.assign({ to_post: [], coming: [], counts: {}, you: { role: 'owner' } }, over);
const draw = (m, d, S) => m.html(Object.assign({ data: d, open: {}, busy: null, say: null, form: null, copied: null }, S || {}), NOW);

function rig(due, reply) {
    const sent = [], el = { innerHTML: '', hidden: true };
    const m = load();
    const ctl = m.controller(el, {
        now: () => NOW,
        backend: { due: () => (due instanceof Error ? Promise.reject(due) : Promise.resolve(typeof due === 'function' ? due() : due)),
            post: (id, what, body) => { sent.push([id, what, JSON.parse(JSON.stringify(body))]); return reply ? reply(what) : Promise.resolve({}); } } });
    const press = (act, attrs) => ctl.onClick({ target: { closest: () => ({ disabled: false, getAttribute: (k) => (k === 'data-jbn' ? act : (attrs || {})[k] || null) }) } });
    return { ctl, el, sent, press };
}

test('nothing to do and nothing coming draws nothing', async () => {
    assert.strictEqual(draw(load(), answer()), '');
    const r = rig(answer());
    await r.ctl.load();
    assert.strictEqual(r.el.hidden, true);
});

test('a server without this route, or a signed-out page, draws nothing', async () => {
    const r = rig(Object.assign(new Error('Not found'), { status: 404 }));
    await r.ctl.load();
    assert.strictEqual(r.el.innerHTML + r.el.hidden, 'true');
});

test('a post whose time has come: words to copy, picture to save, one button per platform', () => {
    const h = draw(load(), answer({ to_post: [post({ platforms: [plat(), plat({ platform: 'instagram', words: 'Short' })] })] }));
    assert.match(h, /Time to post <span class="jbn-count">1</);
    assert.match(h, /Copy the words/);
    assert.match(h, /href="\/uploads\/a\.png" download="winter-special-1\.png">Save the picture</);
    assert.match(h, /src="\/uploads\/a\.png\?w=640"/);
    assert.match(h, /I posted it on Facebook/);
    assert.match(h, /I posted it on Instagram/);
    assert.match(h, /Short/);
});

test('a failed post says why; a done one can be undone; one that goes by itself has no button', () => {
    const m = load();
    const failed = draw(m, answer({ to_post: [post({ failed: true, platforms: [plat({ status: 'failed', reason: 'Connect the page again.' })] })] }));
    assert.match(failed, /did not go out on Facebook\. Connect the page again\./);
    const mixed = draw(m, answer({ to_post: [post({ platforms: [plat({ status: 'posted', at: '2026-12-25T15:05:00Z', words: null }), plat({ platform: 'instagram', status: 'auto', words: null }), plat({ platform: 'youtube' })] })] }));
    assert.match(mixed, /Posted on Facebook/);
    assert.match(mixed, /Undo/);
    assert.match(mixed, /Instagram goes out by itself/);
    assert.doesNotMatch(mixed, /I posted it on Instagram/);
});

test('hostile text stays text and only this site\'s own pictures are drawn', () => {
    const h = draw(load(), answer({ to_post: [post({ title: '<img src=x onerror=alert(1)>', media: [{ src: 'https://evil.example/x.png' }, { src: '//evil.example/x.png' }, { src: '/a"onerror=1' }],
        platforms: [plat({ words: '</p><script>1</script>' })] })] }));
    assert.doesNotMatch(h, /<script>|<img|evil\.example/);
    assert.match(h, /&lt;script&gt;/);
});

test('posts for later and posts that go by themselves are one line until opened', () => {
    const m = load();
    const d = answer({ to_post: [post({ id: 'l1', when: 'later', scheduled_at: '2026-12-29T15:00:00Z' }), post({ id: 'n1', when: 'no_date', scheduled_at: null })],
        coming: [post({ id: 'c1', scheduled_at: '2026-12-28T15:00:00Z', platforms: [plat({ status: 'auto', words: null }), plat({ platform: 'instagram' })] })] });
    const shut = draw(m, d);
    assert.match(shut, /Approved, yours to post<\/b><span>2 posts, next/);
    assert.match(shut, /Going out by itself<\/b><span>1 post, next/);
    assert.doesNotMatch(shut, /I posted it|Take it out/);
    const open = draw(m, d, { open: { later: true, coming: true } });
    assert.match(open, /No day picked/);
    assert.match(open, /Take it out/);
    assert.match(open, /On Instagram you post it yourself/);
});

test('being taken out, not confirmed and waiting for the schedule are said, and offer no second try', () => {
    const m = load(), S = { open: { coming: true } };
    const one = (over) => draw(m, answer({ coming: [post(Object.assign({ platforms: [plat({ status: 'auto', words: null })] }, over))] }), S);
    assert.match(one({ recall: { then: 'withdrawn' } }), /It will not be posted/);
    assert.match(one({ recall: { then: 'approved', scheduled_at: '2026-12-30T15:00:00Z' } }), /Being moved to/);
    const late = one({ platforms: [plat({ status: 'unconfirmed', words: null })] });
    assert.match(late, /has not confirmed it yet/);
    assert.doesNotMatch(late + one({ waiting: true }) + one({ recall: { then: 'approved' } }), /data-jbn="out"/);
});

test('"I posted it" sends the version that was read, and undo is offered after the post has left the list', async () => {
    let list = answer({ to_post: [post()] });
    const r = rig(() => list, () => { list = answer(); return Promise.resolve({ state: 'published' }); });
    await r.ctl.load();
    await r.press('posted', { 'data-id': 'p1', 'data-platform': 'facebook' });
    assert.deepStrictEqual(r.sent[0], ['p1', 'posted', { version: 2, platform: 'facebook' }]);
    assert.match(r.el.innerHTML, /is marked as posted on Facebook/);
    assert.match(r.el.innerHTML, /Undo/);
    await r.press('undo', { 'data-id': 'p1', 'data-platform': 'facebook' });
    assert.deepStrictEqual(r.sent[1], ['p1', 'posted', { version: 2, platform: 'facebook', undo: true }]);
    assert.match(r.el.innerHTML, /Put back/);
});

test('a refused press shows the server\'s sentence and is not called done', async () => {
    const r = rig(answer({ to_post: [post()] }), () => Promise.reject(Object.assign(new Error('Only a post the owner approved is posted'), { status: 409, code: 'not_owner_approved' })));
    await r.ctl.load();
    await r.press('posted', { 'data-id': 'p1', 'data-platform': 'facebook' });
    assert.match(r.el.innerHTML, /Only a post the owner approved is posted/);
    assert.doesNotMatch(r.el.innerHTML, /marked as posted/);
});

test('two quick presses send one request', async () => {
    let go;
    const r = rig(answer({ to_post: [post()] }), () => new Promise((ok) => { go = ok; }));
    await r.ctl.load();
    const a = r.press('posted', { 'data-id': 'p1', 'data-platform': 'facebook' });
    r.press('posted', { 'data-id': 'p1', 'data-platform': 'facebook' });
    go({});
    await a;
    assert.strictEqual(r.sent.length, 1);
});

test('moving a post: a day that has passed is not sent; a good one is sent as an instant; too late is said', async () => {
    const c = post({ scheduled_at: '2026-12-28T15:00:00Z', platforms: [plat({ status: 'auto', words: null })] });
    const r = rig(answer({ coming: [c] }), () => Promise.resolve({ may_be_too_late: true, says: 'It may still go out.' }));
    r.ctl.S.open.coming = true;
    await r.ctl.load();
    r.press('move', { 'data-id': 'p1' });
    assert.match(r.el.innerHTML, /type="date"/);
    const submit = (date, time) => r.ctl.onSubmit({ preventDefault() {}, target: { closest: () => ({ getAttribute: () => 'p1', elements: { date: { value: date }, time: { value: time } } }) } });
    submit('2026-12-01', '09:00');
    assert.strictEqual(r.sent.length, 0);
    assert.match(r.el.innerHTML, /has not passed yet/);
    await submit('2027-01-05', '09:30');
    assert.strictEqual(r.sent[0][1], 'unschedule');
    assert.strictEqual(r.sent[0][2].scheduled_at, new Date(2027, 0, 5, 9, 30).toISOString());
    assert.match(r.el.innerHTML, /It may still go out/);
});

test('a refresh never redraws a form a person is typing in', async () => {
    const r = rig(answer({ coming: [post({ platforms: [plat({ status: 'auto', words: null })] })] }));
    r.ctl.S.open.coming = true;
    await r.ctl.load();
    r.press('move', { 'data-id': 'p1' });
    const before = r.el.innerHTML;
    await r.ctl.load();
    assert.strictEqual(r.el.innerHTML, before);
});

test('copied is said only when the browser really copied', async () => {
    const doc = (ok) => ({ createElement: () => ({ style: {}, setAttribute() {}, select() {}, setSelectionRange() {} }), body: { appendChild() {}, removeChild() {} }, execCommand: () => ok });
    assert.strictEqual(await load({ navigator: { clipboard: { writeText: () => Promise.resolve() } } }).copyText('x'), true);
    assert.strictEqual(await load({ navigator: { clipboard: { writeText: () => Promise.reject(new Error('no')) } }, document: doc(false) }).copyText('x'), false);
    assert.strictEqual(await load({ navigator: {}, document: doc(true) }).copyText('x'), true);
});

test('no browser storage, no fixed colours, touch size buttons', () => {
    assert.doesNotMatch(SRC, /localStorage|sessionStorage|indexedDB/i);
    const css = load().CSS;
    assert.doesNotMatch(css, /#[0-9a-f]{3,8}\b|rgb\(/i);
    assert.match(css, /\.jbn-btn\{[^}]*min-height:44px/);
});
