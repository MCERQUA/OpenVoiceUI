// app-harness.js: runs the REAL conversation class, mode manager, transcript, push-to-talk, mode selector and wake
// button of src/app.js together, over a small page (mini-dom.js), a made-up server and a made-up microphone.
// Timers and the clock are fake, so five minutes of silence take no time.
//   APP_SRC=/path/to/another/app.js   runs the same tests on another copy (an older one: the tests must fail there)
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const { makeDocument } = require('./mini-dom.js');

const APP = process.env.APP_SRC || path.join(__dirname, '..', '..', 'src', 'app.js');
const ROOT = path.join(path.dirname(APP), '..');
const SRC = fs.readFileSync(APP, 'utf8');

function cut(from, to) {
    const a = SRC.indexOf(from);
    if (a < 0) throw new Error('not in app.js: ' + from);
    const b = SRC.indexOf(to, a);
    if (b < 0) throw new Error('not in app.js after "' + from + '": ' + to);
    return SRC.slice(a, b);
}

// an ES module of the app as plain code; '' when that app does not have it yet
function moduleCode(rel, globalName) {
    const file = path.join(ROOT, rel);
    if (!fs.existsSync(file)) return '';
    const names = [];
    const code = fs.readFileSync(file, 'utf8')
        .replace(/^import .*$/gm, '')
        .replace(/^export\s*\{([^}]*)\};?\s*$/gm, (_, list) => { names.push(...list.split(',').map((s) => s.trim()).filter(Boolean)); return ''; })
        .replace(/^export\s+(async\s+function|function|const|let|class)\s+([\w$]+)/gm, (_, kind, name) => { names.push(name); return `${kind} ${name}`; });
    return `window.${globalName} = (() => {\n${code}\nreturn { ${names.join(', ')} };\n})();`;
}

// the same modules as objects, for tests that cut single pieces out of app.js: { OwnerNotice, richText }
function uiModules() {
    const box = {};
    for (const name of ['OwnerNotice', 'richText'].filter((n) => fs.existsSync(path.join(ROOT, `src/ui/${n}.js`)))) new Function('window', 'location', moduleCode(`src/ui/${name}.js`, name))(box, { origin: 'https://app.test' });
    return box;
}

const PAGE = `
<div id="settings-drawer"><span class="status-dot" id="status-dot"></span></div><span id="status-text"></span>
<div class="error-message" id="error-message"></div><div id="face-notification"></div>
<div class="thought-bubbles" id="thought-bubbles"></div>
<div id="clawdbot-container" style="display: none !important"><div id="chat-history"></div></div>
<button class="talk-btn call-button" id="call-button"><span id="call-icon"></span><span id="call-word"></span></button>
<div id="tp-live"></div>
<button id="stop-button"></button><button id="wake-button"></button><button id="ptt-button"></button>
<button id="mode-button"></button><div id="mode-picker"></div>
<button id="transcript-button"><span id="transcript-unread"></span></button>
<div id="transcript-panel"><div id="tp-header"></div><div class="tp-messages" id="transcript-messages"></div>
<form id="tp-input-form"><div id="tp-file-preview"><img id="tp-file-thumb"><span id="tp-file-name"></span>
<span id="tp-file-status"></span><button type="button" class="tp-file-clear"></button></div>
<input type="text" id="tp-text-input"><input type="file" id="tp-file-input"><button type="submit" class="tp-send-btn"></button></form></div>`;

// anything can be called on it and nothing happens
const quiet = () => new Proxy({}, { get: (t, k) => (k in t ? t[k] : () => undefined), set: (t, k, v) => { t[k] = v; return true; } });

const named = (name) => Object.assign(new Error(name), { name });

// mic: ok | denied | missing | taken | broken (it does not start and gives no reason) | nosr (no speech recognition
// in this browser). app.mic and app.speechError change it while the app runs; app.errorAfter: ms until that error comes.
// html: more of the page; browser: more of the browser (history, matchMedia ...); pieces(run): more of the app;
// early(w): what he does before the page has the recogniser for calls
function makeApp({ mic = 'ok', online = true, permission = 'prompt', profile = {}, html = '', browser = {}, pieces = () => {}, early = () => {} } = {}) {
    const doc = makeDocument(PAGE + html);
    const app = { doc, posts: [], recognizers: [], reloads: 0, mic, permission, answers: [] };
    let now = 1_900_000_000_000, seq = 0;
    let timers = [];
    const setT = (fn, ms = 0, ...a) => { const t = { id: ++seq, at: now + ms, fn: () => fn(...a), every: 0 }; timers.push(t); return t.id; };
    const setI = (fn, ms) => { const t = { id: ++seq, at: now + ms, fn, every: ms }; timers.push(t); return t.id; };
    const clear = (id) => { timers = timers.filter((t) => t.id !== id); };
    const micro = async () => { for (let i = 0; i < 25; i++) await new Promise((r) => setImmediate(r)); };
    app.settle = micro;
    app.advance = async (ms) => {
        const end = now + ms;
        await micro();
        for (;;) {
            const due = timers.filter((t) => t.at <= end).sort((a, b) => a.at - b.at || a.id - b.id)[0];
            if (!due) break;
            now = Math.max(now, due.at);
            if (due.every) due.at += due.every; else timers = timers.filter((t) => t !== due);
            due.fn();
            await micro();
        }
        now = end;
        await micro();
    };
    class FakeDate extends Date { constructor(...a) { if (a.length) super(...a); else super(now); } static now() { return now; } }

    class SpeechRecognition {
        constructor() { app.recognizers.push(this); this.starts = 0; this.on = false; }
        start() {
            if (this.on) throw named('InvalidStateError');
            if (app.mic === 'broken') throw named('UnknownError');
            this.starts++; this.on = true;
            const err = app.speechError || (app.mic === 'denied' ? 'not-allowed' : null);
            if (err) setT(() => { this.on = false; this.onerror?.({ error: err }); this.onend?.(); }, app.errorAfter || 30);
        }
        stop() { if (this.on) { this.on = false; setT(() => this.onend?.(), 10); } }
        abort() { this.stop(); }
    }
    const box = {
        document: doc, console: { log() {}, warn() {}, error() {}, info() {} },
        setTimeout: setT, clearTimeout: clear, setInterval: setI, clearInterval: clear, requestAnimationFrame: (f) => setT(f, 16),
        Date: FakeDate, TextDecoder, TextEncoder, AbortController, URL, Blob, FormData, Event, Promise,
        atob, btoa, matchMedia: () => ({ matches: false }), innerWidth: 390, innerHeight: 844,
        addEventListener() {}, removeEventListener() {},
        location: { reload: () => { app.reloads++; }, origin: 'https://app.test', search: '', hostname: 'app.test', protocol: 'https:', host: 'app.test' },
        localStorage: { getItem: () => null, setItem() {}, removeItem() {} },
        navigator: {
            get onLine() { return online; }, userAgent: 'Mozilla/5.0 (Linux; Android 14) Chrome/141',
            permissions: { query: async () => ({ state: app.permission }) },
            mediaDevices: { getUserMedia: async () => {
                app.gum = (app.gum || 0) + 1;
                const why = { denied: 'NotAllowedError', missing: 'NotFoundError', taken: 'NotReadableError' }[app.mic];
                if (why) throw named(why);
                return { getTracks: () => [{ stop() {} }] };
            } },
        },
        CONFIG: { serverUrl: '' }, _gatewayState: { gateway_id: '', gateway_agent_id: '' }, _activeProfileData: profile,
        FaceModule: quiet(), WaveformModule: quiet(), MusicModule: quiet(), DJSoundboard: quiet(), CanvasControl: { isVisible: false },
        AgentActivityChip: quiet(), HaloSmokeFace: quiet(), BigHeadFace: quiet(), providerManager: quiet(),
        ActionConsole: { lines: [], addEntry(k, t) { this.lines.push(t); }, processActions() {} },
        AuthModule: { fresh: 0, async refreshSessionCookie() { this.fresh++; } },
        AudioContext: class { constructor() { this.state = 'running'; this.destination = {}; } createAnalyser() { return { connect() {}, frequencyBinCount: 4 }; } async resume() {} },
        convPath: (a) => '/api/conversation/' + a,
        runMusicTags() {}, openCanvasUrlTag: () => false, openBrowseTag() {}, runBrowseActionTags() {},
        __canvasAction: { extract: () => [], strip: (t) => t, dispatch() {}, dispatchFrom() {} },
        makeProactiveDeduper: () => () => true,
        ...browser,
    };
    box.window = box; box.self = box; box.globalThis = box;
    if (mic !== 'nosr') box.SpeechRecognition = box.webkitSpeechRecognition = browser.SpeechRecognition || SpeechRecognition;

    // The server. app.answers: one entry per expected message, the last one repeats. An entry is a list of events
    // (objects sent one by one; a number waits that many ms; 'break' = the line breaks; 'end' = it closes; 'silence' =
    // it stays open and says nothing), or { status }, or 'offline'.
    box.fetch = (url, init = {}) => {
        if (!String(url).includes('/api/conversation?stream=1')) {
            app.posts.push({ url, body: typeof init.body === 'string' ? JSON.parse(init.body) : null });
            const other = app.other?.(url, init);
            return other !== undefined ? other : Promise.resolve({ ok: true, status: 200, json: async () => ({ ok: true }), text: async () => '' });
        }
        const body = JSON.parse(init.body);
        app.posts.push({ url, body, at: now });
        const plan = app.answers.length > 1 ? app.answers.shift() : app.answers[0];
        const aborted = new Promise((_, no) => init.signal?.addEventListener('abort', () => no(named('AbortError'))));
        aborted.catch(() => {});
        if (plan === 'offline') return Promise.reject(new TypeError('Failed to fetch'));
        if (plan && plan.status) return Promise.resolve({ ok: false, status: plan.status, json: async () => ({}), text: async () => '' });
        const events = [...(plan || [{ type: 'text_done', response: 'Sure.' }, { type: 'no_audio' }])];
        const read = async () => {
            const e = events.shift();
            if (e === undefined || e === 'end') return { done: true };
            if (e === 'break') throw new TypeError('network error');
            if (e === 'silence') return new Promise(() => {});
            if (typeof e === 'number') { await new Promise((r) => setT(r, e)); return read(); }
            return { done: false, value: new TextEncoder().encode(JSON.stringify(e) + '\n') };
        };
        return Promise.race([aborted, Promise.resolve({
            ok: true, status: 200,
            body: { getReader: () => ({ read: () => Promise.race([aborted, read()]), cancel: async () => {} }) },
        })]);
    };

    vm.createContext(box);
    const run = (code, name) => vm.runInContext(code, box, { filename: name });
    for (const name of ['OwnerNotice', 'richText', 'OneThing'].filter((n) => fs.existsSync(path.join(ROOT, `src/ui/${n}.js`)))) run(moduleCode(`src/ui/${name}.js`, name), name + '.js');
    run(moduleCode('src/providers/WebSpeechSTT.js', '_speechModule'), 'WebSpeechSTT.js');
    run(moduleCode('src/core/ownVoice.js', '_ownVoice') + '\nvar isOwnVoice = window._ownVoice?.isOwnVoice;', 'ownVoice.js');
    run(moduleCode('src/core/characterMoves.js', '_moves') + '\nvar { character, runCharacterTags, CHARACTER_TAGS } = window._moves || {};', 'characterMoves.js');
    run('var WebSpeechSTT = _speechModule.WebSpeechSTT;', 'x');
    run(moduleCode('src/core/pushChannel.js', '_push') + '\nvar PushWakeGuard = _push.PushWakeGuard;', 'pushChannel.js');
    run(cut('        // ===== STATUS MODULE =====', '        // ===== CAMERA MODULE =====').replace('const StatusModule', 'var StatusModule'), 'status');
    run(cut('        // ===== UI MODULE =====', '        // ===== AGENT ACTIVITY CHIP =====').replace('const UIModule', 'var UIModule'), 'ui');
    run(cut('        window.TranscriptPanel = {', '        // ===== ACTION CONSOLE ====='), 'transcript');
    run(cut('        class ClawdBotMode {', '        // ===== MODE SWITCHING =====') + '\nwindow.ClawdBotMode = ClawdBotMode;', 'conversation');
    run(cut('        // ===== MODE SWITCHING =====', '        // ===== CLAWDBOT MODE STYLING ====='), 'modes');
    run(cut('        window.PTTButton = {', '        window.PTTButton.init();'), 'ptt');
    run('window.ListenPanel = { open() {}, close() {} }; window.AgentToAgentPanel = { show() {}, hide() {} };', 'x');
    run(cut('        // ===== MODE SELECTOR (mode-button) =====', '        // ===== AGENT-TO-AGENT PANEL ====='), 'selector');
    run(cut('        // ===== WAKE WORD TOGGLE FUNCTION =====', '        // ===== CLAWDBOT EVENT HANDLERS ====='), 'wake');
    pieces(run);

    const w = box;
    w.TranscriptPanel.init();
    // As the page does it when the server needs a moment: a first recogniser object, which it also passes round, and
    // later the one for calls.
    w.ModeManager.init(null);
    w._sttInstance = w.ModeManager.clawdbotMode.stt;
    early(w);
    const stt = new w.WebSpeechSTT();
    if (w.ModeManager.attachSTT) w.ModeManager.attachSTT(stt);
    else { w.ModeManager.clawdbotMode.stt = stt; w.ModeManager.clawdbotMode.watchSpeech?.(); }
    w.wakeDetector = new w._speechModule.WakeWordDetector();
    const cm = w.ModeManager.clawdbotMode;
    app.spoken = [];
    cm.playAudio = (a) => { app.spoken.push(a); };
    doc.getElementById('call-button').addEventListener('click', () => w.ModeManager.toggleVoice());

    const messages = () => doc.getElementById('transcript-messages');
    const visible = (el) => { for (let e = el; e; e = e.parentElement) if (e.style.display === 'none' || e.id === 'clawdbot-container') return false; return true; };
    Object.assign(app, {
        w, cm, stt,
        now: () => now,
        type: (text, opts) => { w.TranscriptPanel.addMessage('user', text); return cm.sendMessage(text, { skipDisplay: true, ...opts }); },
        sent: () => app.posts.filter((p) => String(p.url).includes('stream=1') && p.body.message !== '__session_start__').map((p) => p.body.message),
        say: (words) => { const r = [{ transcript: words }]; r.isFinal = true; stt.recognition.onresult({ resultIndex: 0, results: [r] }); },
        // what the owner can read in the transcript: notes of the app, bubbles, dots
        notes: () => messages().children.filter((m) => m.classList.contains('tp-note') && visible(m)).map((m) => m.querySelector('.tp-note-text').textContent),
        note: () => messages().children.filter((m) => m.classList.contains('tp-note') && visible(m)).pop() || null,
        bubbles: () => messages().children.filter((m) => m.classList.contains('tp-msg')).map((m) => (m.querySelector('.tp-text')?.textContent ?? '(dots)')),
        dots: () => messages().querySelectorAll('.tp-dots').length,
        button: (label, root) => (root || doc.body).querySelectorAll('button').filter((b) => b.textContent === label && visible(b)).pop() || null,
        cards: () => doc.body.querySelectorAll('.owner-card').map((c) => c.querySelector('.owner-card-text').textContent),
        lit: () => doc.getElementById('call-button').classList.contains('active'),
        dot: () => doc.getElementById('status-dot').className.replace('status-dot', '').trim(),
        tapTalk: async () => { doc.getElementById('call-button').click(); await app.advance(200); },
    });
    return app;
}

// tiny runner: check(name, fn) ... finish()
const checks = [];
const check = (name, fn) => checks.push([name, fn]);
async function finish() {
    let failed = 0;
    for (const [name, fn] of checks) {
        try { await fn(); console.log('ok   ' + name); }
        catch (e) { failed++; console.log('FAIL ' + name + '\n     ' + String(e.message).split('\n').slice(0, 6).join('\n     ')); }
    }
    console.log(`\n${checks.length - failed} passed, ${failed} failed  (${APP})`);
    process.exit(failed ? 1 : 0);
}

module.exports = { APP, ROOT, SRC, cut, makeApp, moduleCode, uiModules, check, finish };
