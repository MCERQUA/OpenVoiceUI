// proactive-browse-tag.test.js — a PUSHED [BROWSE:url] / [BROWSE_ACTION:{...}] must act, like a reply's.
//
//   node tests/js/proactive-browse-tag.test.js
//   APP_SRC=/path/to/app.js node tests/js/proactive-browse-tag.test.js
//
// 2026-12-02 (mrglass): `voice-say --push "... [BROWSE:https://...]"` was stripped from the text but
// never started the co-browse session or opened the viewer: only the streamed reply path handled
// BROWSE. Fix: openBrowseTag / runBrowseActionTags shared by the reply, _processCommandTags and
// _handleProactiveMessage. Runs the REAL functions sliced out of src/app.js against a fake DOM.
// Positive AND negative cases: no tag -> no /api/browse/* call, viewer never opened.

const assert = require('assert');
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const APP = process.env.APP_SRC || path.join(__dirname, '..', '..', 'src', 'app.js');
const SRC = fs.readFileSync(APP, 'utf8');

function braceBlock(src, from) {
    let depth = 0;
    for (let i = from; i < src.length; i++) {
        const c = src[i];
        if (c === '{') depth++;
        else if (c === '}') { depth--; if (depth === 0) return i + 1; }
        else if (c === '"' || c === "'" || c === '`') {
            const q = c;
            for (i++; i < src.length && src[i] !== q; i++) if (src[i] === '\\') i++;
        } else if (c === '/' && src[i + 1] === '/' && src[i - 1] !== '\\') {
            while (i < src.length && src[i] !== '\n') i++;
        }
    }
    throw new Error('unbalanced block at ' + from);
}
function slice(marker, required = true) {
    const at = SRC.indexOf(marker);
    if (at < 0) { if (required) throw new Error('not found in app.js: ' + marker); return ''; }
    const open = SRC.indexOf(') {', at) + 2;
    return SRC.slice(at, braceBlock(SRC, open));
}

const RESOLVE = slice('function resolveCanvasUrl(url) {');
const EXTRACT = slice('function extractBracketJsonTags(');
const CANVAS_HELPER = slice('function openCanvasUrlTag(');
const BROWSE = slice('function openBrowseTag(');
const BROWSE_ACT = slice('function runBrowseActionTags(');
const PUSH = slice('async _handleProactiveMessage(data) {');

function world() {
    const iframe = { src: '' };
    const log = { fetch: [], show: 0, shown: [] };
    const ctx = {
        console: { log: () => {}, warn: () => {}, error: () => {} },
        window: { AGENT_CONFIG: { devsiteMap: {} }, CanvasMenu: { loadManifest: async () => {} } },
        document: { getElementById: (id) => (id === 'canvas-iframe' ? iframe : null) },
        ActionConsole: { addEntry: () => {} },
        AgentActivityChip: { handleTag: () => {} },
        CanvasControl: { show: () => { log.show++; }, showPage() {}, hide() {}, showMenu: () => true },
        fetch: async (u, o) => { log.fetch.push([u, o && o.body]); return { ok: true }; },
    };
    vm.createContext(ctx);
    vm.runInContext(`${RESOLVE}\n${EXTRACT}\n${CANVAS_HELPER}\n${BROWSE}\n${BROWSE_ACT}\nclass M {
        constructor() { this.config = { serverUrl: '' }; this.callbacks = { onMessage() {} };
                        this.isPlaying = false; this.audioQueue = []; }
        displayMessage(role, t) { __log.shown.push(t); }
        playAudio(a) { this.isPlaying = true; }
        _pushWakeGuard() { return { pause: () => false }; }
        ${PUSH}
    }\nthis.M = M;`, Object.assign(ctx, { __log: log }));
    return { m: new ctx.M(), iframe, log, ctx };
}
const tick = () => new Promise(r => setTimeout(r, 5));
const starts = (log) => log.fetch.filter(f => f[0].endsWith('/api/browse/start'));
const acts = (log) => log.fetch.filter(f => f[0].endsWith('/api/browse/action'));

(async () => {
    // POSITIVE: push with [BROWSE:url] starts the session and opens the viewer.
    let w = world();
    await w.m._handleProactiveMessage({ text: 'Looking it up [BROWSE:https://example.com]' });
    await tick();
    assert.strictEqual(starts(w.log).length, 1, 'push BROWSE must POST /api/browse/start');
    assert.ok(starts(w.log)[0][1].includes('https://example.com'), 'start body carries the url');
    assert.ok(w.iframe.src.startsWith('/browse-viewer'), 'viewer iframe opened');
    assert.ok(w.log.show >= 1, 'canvas shown');
    console.log('PASS positive: push [BROWSE:url] starts session + opens viewer');

    // POSITIVE: push with [BROWSE_ACTION:{...}] drives the browser.
    w = world();
    await w.m._handleProactiveMessage({ text: 'Clicking [BROWSE_ACTION:{"action":"click","selector":"#go"}]' });
    await tick();
    assert.strictEqual(acts(w.log).length, 1, 'push BROWSE_ACTION must POST /api/browse/action');
    assert.ok(acts(w.log)[0][1].includes('"click"'));
    console.log('PASS positive: push [BROWSE_ACTION] posts the action');

    // NEGATIVE: push without a tag does nothing browse-related.
    w = world();
    await w.m._handleProactiveMessage({ text: 'Just a plain update, nothing to browse.' });
    await tick();
    assert.strictEqual(starts(w.log).length, 0);
    assert.strictEqual(acts(w.log).length, 0);
    assert.strictEqual(w.iframe.src, '', 'viewer not opened');
    console.log('PASS negative: no tag -> no browse call, viewer untouched');

    // NEGATIVE: private/internal URL stays blocked on the push path.
    w = world();
    await w.m._handleProactiveMessage({ text: '[BROWSE:http://127.0.0.1:8080/admin]' });
    await tick();
    assert.strictEqual(starts(w.log).length, 0, 'private URL must not start a session');
    console.log('PASS negative: private URL blocked');

    // STREAMED path semantics: dedupe via processed set + guard wrapper preserved.
    w = world();
    const processed = new Set(); const guarded = [];
    const guard = (l, fn) => { guarded.push(l); return fn(); };
    const t = 'ok [BROWSE:https://example.com]';
    w.ctx.openBrowseTag(t, { processed, guard });
    w.ctx.openBrowseTag(t, { processed, guard });   // second streaming delta pass
    await tick();
    assert.strictEqual(starts(w.log).length, 1, 'dedupe: one start across repeated passes');
    assert.deepStrictEqual(guarded, ['browse']);
    console.log('PASS streamed: deduped once, guard used');
})().catch(e => { console.error('FAIL', e.message); process.exit(1); });
