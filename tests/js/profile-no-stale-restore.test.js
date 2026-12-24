// profile-no-stale-restore.test.js — FE-5: a stale browser-cached profile must never be
// re-activated on the server at page load.
//
//   node tests/js/profile-no-stale-restore.test.js
//
// Runs ProviderManager-style QuickSettings init() and refresh() from src/app.js (extracted, run in a vm
// with fake fetch/localStorage/document) with localStorage holding a stale
// active_profile_id and the server reporting a different active profile. Asserts: no POST
// /api/profiles/activate, the dropdown follows the server, and init never reads browser storage.

const assert = require('assert');
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const APP = process.env.APP_SRC || path.resolve(__dirname, '..', '..', 'src', 'app.js');
const src = fs.readFileSync(APP, 'utf8');
const start = src.indexOf("_DEFAULT_PROFILE: 'default',");
const initAt = src.indexOf('async init() {', start);
const end = src.indexOf('async switchAgent(', initAt);   // init(), then refresh()
assert(start > 0 && initAt > start && end > initAt, 'could not locate init() in app.js');
const body = src.slice(initAt, end).trim().replace(/,\s*$/, '');

(async () => {
    const calls = [];
    const storageReads = [];
    const store = { active_profile_id: 'default' }; // stale
    const select = { innerHTML: '', appended: [], appendChild(o) { this.appended.push(o); }, value: '' };
    const ctx = {
        console,
        window: { _gatewayState: {}, applyProfile() {} },
        TranscriptPanel: {},
        localStorage: {
            getItem(k) { storageReads.push(k); return store[k] ?? null; },
            setItem(k, v) { store[k] = v; },
        },
        document: {
            getElementById: id => (id === 'voice-mode-select' ? select : null),
            createElement: () => ({}),
        },
        fetch: async (url, opts) => {
            calls.push({ url, method: (opts && opts.method) || 'GET' });
            if (url === '/api/profiles') {
                return { json: async () => ({ active: 'comms-brain', profiles: [{ id: 'default', name: 'Default' }, { id: 'comms-brain', name: 'Comms' }] }) };
            }
            return { json: async () => ({}) };
        },
    };
    ctx.QS = null;
    vm.createContext(ctx);
    vm.runInContext('QS = { _profiles: [], _DEFAULT_PROFILE: "default", _updateDeleteBtn() {}, ' + body + ' }', ctx);
    await ctx.QS.init();

    const activates = calls.filter(c => c.url === '/api/profiles/activate');
    assert.strictEqual(activates.length, 0, 'init() must not POST /api/profiles/activate (stale localStorage restore): ' + JSON.stringify(activates));
    assert.strictEqual(storageReads.length, 0, 'init() must not read browser storage: ' + storageReads);
    const sel = select.appended.find(o => o.selected);
    assert(sel && sel.value === 'comms-brain', 'dropdown must follow the server active profile');
    assert.strictEqual(store.active_profile_id, 'default', 'init() must not write browser storage');
    // refresh() (the window becomes visible again): an answer with names only, which is what comes
    // back once the session cookie has run out, never replaces the full list.
    const full = [{ id: 'default', name: 'Default', adapter_config: {} }, { id: 'comms-brain', name: 'Comms', adapter_config: { agentId: 'comms' } }];
    const bare = ({ id, name }) => ({ id, name });
    const more = [...full, { id: 'new', name: 'New', adapter_config: {} }];
    async function refresh(answers, renewsTo) {
        const seen = { asked: 0, renewed: 0 };
        ctx.AuthModule = { refreshSessionCookie: async () => { seen.renewed++; return renewsTo; } };
        ctx.fetch = async () => {
            const profiles = answers[Math.min(seen.asked++, answers.length - 1)];
            return { json: async () => ({ active: 'comms-brain', profiles }) };
        };
        ctx.QS._profiles = full;
        await ctx.QS.refresh();
        return [ctx.QS._profiles, seen.asked, seen.renewed];
    }
    // names only, then the full list: the cookie is renewed once and the new agent arrives whole
    assert.deepStrictEqual(await refresh([more.map(bare), more], 'token'), [more, 2, 1]);
    // names only twice: the full list stays, no third try
    assert.deepStrictEqual(await refresh([more.map(bare)], 'token'), [full, 2, 1]);
    // no session left: asked once, the full list stays
    assert.deepStrictEqual(await refresh([more.map(bare)], null), [full, 1, 1]);
    // a full answer is taken as before, with no renewal
    assert.deepStrictEqual(await refresh([more], 'token'), [more, 1, 0]);
    console.log('PASS profile-no-stale-restore');
})().catch(e => { console.error('FAIL', e.message); process.exit(1); });
