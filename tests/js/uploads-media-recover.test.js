// src/core/uploadsMediaRecover.js: an owner's /uploads/ media recovers after the session went stale (SEC-062),
// and nothing about it loosens auth: the bytes still come only after the SERVER minted a fresh grant.
const assert = require('assert');
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const src = fs.readFileSync(path.join(__dirname, '..', '..', 'src', 'core', 'uploadsMediaRecover.js'), 'utf8');

function el(tag, attrs, parent) {
    return {
        tagName: tag, attrs: Object.assign({}, attrs), parentNode: parent || null, loads: 0, currentTime: 0,
        sets: [], listeners: {},
        getAttribute(k) { return k in this.attrs ? this.attrs[k] : null; },
        removeAttribute(k) { delete this.attrs[k]; },
        setAttribute(k, v) { this.attrs[k] = v; this.sets.push(v); },
        load() { this.loads++; },
        addEventListener(t, fn) { this.listeners[t] = fn; },
    };
}

// probe: status the HEAD probe sees; grant: status of POST /api/uploads/grant; framed: page sits in the shell iframe.
// around: the address of the window around the page (a browser hands a message only to the address it names).
function page({ probe = 401, grant = 204, framed = false, href = 'https://t.example/pages/gallery.html', around = 'https://t.example', opts } = {}) {
    const calls = [], winListeners = {}, docListeners = {}, replaced = [], history = [];
    const shell = { posted: [] };
    const win = {
        URL, Promise, console, setTimeout: (fn) => setTimeout(fn, 0),
        location: { href, origin: new URL(href).origin, replace(u) { replaced.push(u); } },
        history: { state: null, replaceState(s, t, u) { history.push(u); } },
        document: { addEventListener(t, fn, cap) { docListeners[t] = { fn, cap }; } },
        addEventListener(t, fn) { winListeners[t] = fn; },
        removeEventListener(t) { delete winListeners[t]; },
        fetch: async (url, o) => {
            calls.push({ url, o });
            if (o && o.method === 'HEAD') return { ok: probe < 400, status: probe };
            return { ok: grant < 400, status: grant };
        },
    };
    if (framed) {
        win.parent = {
            postMessage(m, to) {
                const answer = () => setTimeout(() => winListeners.message && winListeners.message({ source: win.parent, origin: around, data: { type: 'auth-token', token: 'fresh-tok' } }), 0);
                if (to !== '*' && to !== around) return answer();   // never sees the message, but sends a pass all the same
                shell.posted.push(m);
                // the shell answers request-auth-token with a fresh token (AuthModule._pushAuthTokenToCanvas)
                if (m.action === 'request-auth-token') answer();
            },
        };
    } else {
        win.parent = win;
    }
    win.globalThis = win;
    vm.createContext(win);
    vm.runInContext(src, win);
    const outcomes = [];
    const o = Object.assign({ onOutcome: (x, u) => outcomes.push([x, u]) }, opts || {});
    win.ovuInstallUploadsMediaRecover(win, o);
    const fire = async (target) => { docListeners.error.fn({ target }); await new Promise((r) => setTimeout(r, 20)); };
    return { win, calls, replaced, history, shell, outcomes, fire, docListeners };
}

(async () => {
    // Listener is in the capture phase (media errors do not bubble).
    let p = page();
    assert.strictEqual(p.docListeners.error.cap, true, 'error listener must be capture-phase');

    // POSITIVE, framed canvas page: 401 -> fresh token from the shell -> grant -> picture asked for again.
    p = page({ framed: true });
    let img = el('IMG', { src: '/uploads/IMG_1.png' });
    await p.fire(img);
    const head = p.calls.find((c) => c.o.method === 'HEAD');
    assert.ok(head && head.url === 'https://t.example/uploads/IMG_1.png', 'the failed URL is probed');
    assert.strictEqual(head.o.credentials, 'same-origin');
    const g = p.calls.find((c) => c.url === '/api/uploads/grant');
    assert.ok(g, 'a 401 asks the server for a fresh grant');
    assert.strictEqual(g.o.method, 'POST');
    assert.strictEqual(g.o.headers.Authorization, 'Bearer fresh-tok', 'with a FRESH token from the shell');
    assert.ok(p.shell.posted.some((m) => m.action === 'request-auth-token'));
    assert.deepStrictEqual(img.sets, ['/uploads/IMG_1.png'], 'the picture is loaded again once');
    assert.deepStrictEqual(p.outcomes.map((x) => x[0]), ['granted']);
    console.log('PASS positive: framed page 401 -> fresh token -> grant -> picture reloaded');

    // NEGATIVE: another site around the page is not asked, and a pass it sends is not used.
    const q = page({ framed: true, around: 'https://other.example', grant: 401 });
    await q.fire(el('IMG', { src: '/uploads/IMG_1.png' }));
    assert.deepStrictEqual(q.shell.posted, [], 'the question goes to our own app only');
    const alone = q.calls.find((c) => c.url === '/api/uploads/grant');
    assert.ok(alone && !alone.o.headers.Authorization, 'the pass of another site is not used');
    console.log('PASS negative: another site around the page is neither asked nor believed');

    // Only once per element: a second failure of the same element does nothing (no loop).
    const before = p.calls.length;
    await p.fire(img);
    assert.strictEqual(p.calls.length, before, 'an element is recovered at most once per page load');
    console.log('PASS negative: one retry per element, never a loop');

    // POSITIVE, video keeps its position; <source> reloads its parent.
    p = page({ framed: true });
    const vid = el('VIDEO', { src: '/uploads/clip.mp4' });
    vid.currentTime = 12.5;
    await p.fire(vid);
    assert.strictEqual(vid.loads, 1, 'video reloaded');
    vid.currentTime = 0; vid.listeners.loadedmetadata();
    assert.strictEqual(vid.currentTime, 12.5, 'video resumes where it was');
    const holder = el('VIDEO', {});
    const source = el('SOURCE', { src: '/uploads/b.mp4' }, holder);
    await p.fire(source);
    assert.strictEqual(holder.loads, 1, '<source> failure reloads its <video>');
    console.log('PASS positive: video resumes position; <source> reloads parent media');

    // POSITIVE, the shell (own Clerk token, no bounce).
    p = page({ opts: { getToken: async () => 'shell-tok', noBounce: true } });
    img = el('IMG', { src: '/uploads/x.jpeg' });
    await p.fire(img);
    assert.strictEqual(p.calls.find((c) => c.url === '/api/uploads/grant').o.headers.Authorization, 'Bearer shell-tok');
    assert.deepStrictEqual(img.sets, ['/uploads/x.jpeg']);
    console.log('PASS positive: the shell mints with its own Clerk token and reloads');

    // NEGATIVE: a 404 (missing file) is not an auth problem -> no grant, no bounce, no reload.
    p = page({ probe: 404 });
    img = el('IMG', { src: '/uploads/missing.png' });
    await p.fire(img);
    assert.ok(!p.calls.some((c) => c.url === '/api/uploads/grant'), '404 never asks for a grant');
    assert.strictEqual(p.replaced.length, 0, '404 never bounces');
    assert.deepStrictEqual(img.sets, []);
    console.log('PASS negative: 404 left alone');

    // NEGATIVE: other origins and non-/uploads/ paths are ignored entirely.
    p = page();
    await p.fire(el('IMG', { src: 'https://cdn.other/uploads/a.png' }));
    await p.fire(el('IMG', { src: '/pages/a.png' }));
    await p.fire({ tagName: 'SCRIPT', getAttribute() { return '/uploads/a.js'; } });
    assert.strictEqual(p.calls.length, 0, 'nothing is fetched for foreign/non-uploads/non-media errors');
    console.log('PASS negative: foreign origin, non-/uploads/ and non-media ignored');

    // NEGATIVE + recovery, top-level page whose session is gone: the server REFUSES the grant (401). No media is
    // reloaded on that refusal; instead the page goes through the sign-in shell exactly once, marked.
    p = page({ grant: 401 });
    img = el('IMG', { src: '/uploads/IMG_2.png' });
    await p.fire(img);
    assert.deepStrictEqual(img.sets, [], 'a refused grant never reloads the media');
    assert.strictEqual(p.replaced.length, 1, 'top-level page goes through sign-in once');
    const back = decodeURIComponent(p.replaced[0].replace('/?redirect=', ''));
    assert.strictEqual(back, '/pages/gallery.html?ovu_media_reauth=1');
    await p.fire(el('IMG', { src: '/uploads/IMG_3.png' }));
    assert.strictEqual(p.replaced.length, 1, 'never a second bounce in one page load');
    console.log('PASS negative: refused grant -> no reload; top-level page bounces through sign-in exactly once');

    // NEGATIVE: a page somebody has clicked or typed in is never left (what they wrote would be lost).
    for (const how of ['pointerdown', 'keydown', 'input']) {
        p = page({ grant: 401 });
        p.docListeners[how].fn({ type: how });
        await p.fire(el('IMG', { src: '/uploads/IMG_2.png' }));
        assert.strictEqual(p.replaced.length, 0, how + ': a page in use never goes to sign-in by itself');
        assert.deepStrictEqual(p.outcomes.map((x) => x[0]), ['refused']);
    }
    console.log('PASS negative: a page in use is never left');

    // The return trip: marker is stripped from the URL and a still-refused grant does NOT bounce again.
    p = page({ grant: 401, href: 'https://t.example/pages/gallery.html?a=1&ovu_media_reauth=1#top' });
    assert.deepStrictEqual(p.history, ['/pages/gallery.html?a=1#top'], 'marker removed from the address bar');
    await p.fire(el('IMG', { src: '/uploads/IMG_4.png' }));
    assert.strictEqual(p.replaced.length, 0, 'after the bounce, no second bounce (no loop)');
    console.log('PASS negative: return trip never bounces again');

    // A framed page never navigates the shell's iframe to sign-in (the shell owns sign-in).
    p = page({ framed: true, grant: 401 });
    await p.fire(el('IMG', { src: '/uploads/IMG_5.png' }));
    assert.strictEqual(p.replaced.length, 0);
    assert.deepStrictEqual(p.outcomes.map((x) => x[0]), ['refused']);
    console.log('PASS negative: framed page with refused grant stays put');

    // A probe that already succeeds (grant landed elsewhere meanwhile) just reloads, no grant request.
    p = page({ probe: 200 });
    img = el('IMG', { src: '/uploads/IMG_6.png' });
    await p.fire(img);
    assert.ok(!p.calls.some((c) => c.url === '/api/uploads/grant'));
    assert.deepStrictEqual(img.sets, ['/uploads/IMG_6.png']);
    console.log('PASS positive: probe already 200 -> reload without a grant');
})().catch((e) => { console.error('FAIL', e); process.exit(1); });
