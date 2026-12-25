// What the page says on its own is one sentence the server words; with none, nothing is spoken and the screen
// keeps its line. A turn with no answer offers "Try again" and the call goes on listening.
//   node tests/js/app-own-words.test.js
const assert = require('assert');
const fs = require('fs');
const path = require('path');

const SRC = fs.readFileSync(process.env.APP_SRC || path.join(__dirname, '..', '..', 'src', 'app.js'), 'utf8');

function method(name) {
    const found = new RegExp(`\\n {12}async ${name}\\(([^)\\n]*)\\) \\{\\n`).exec(SRC);
    assert.ok(found, `method ${name} not found`);
    const from = found.index + found[0].length;
    return { args: found[1].split(',').map((a) => a.trim()).filter(Boolean),
        body: SRC.slice(from, SRC.indexOf('\n            },', from)) };
}

const AsyncFunction = Object.getPrototypeOf(async () => {}).constructor;

function call(name, self, env, ...values) {
    const m = method(name);
    return new AsyncFunction(...Object.keys(env), ...m.args, m.body).call(self, ...Object.values(env), ...values);
}

// what _sayOwn asks for and plays, for one answer of the server
async function said(answer, fact, title) {
    const asked = [], played = [];
    const env = {
        CONFIG: { serverUrl: '' }, window: {}, ModeManager: {}, console: { warn: () => {} },
        URL: { createObjectURL: () => 'blob:sound' },
        fetch: async (url, init) => {
            asked.push([url, JSON.parse(init.body)]);
            if (url === '/api/own-words') return answer();
            return { ok: true, blob: async () => ({}) };
        },
    };
    await call('_sayOwn', { _playMutedAnnouncement: (url) => played.push(url) }, env, fact, title);
    return { asked, played };
}

const reply = (body, ok = true) => () => ({ ok, json: async () => body });

(async () => {
    let r = await said(reply({ text: 'Your song is here.' }), 'song_ready', 'T'.repeat(200));
    assert.deepStrictEqual(r.asked.map((a) => a[0]), ['/api/own-words', '/api/tts/generate']);
    assert.strictEqual(r.asked[0][1].title.length, 120);
    assert.strictEqual(r.asked[1][1].text, 'Your song is here.');
    assert.deepStrictEqual(r.played, ['blob:sound']);
    for (const answer of [reply({ text: null }), reply({ error: 'sign in' }, false), () => { throw new Error('down'); }]) {
        r = await said(answer, 'song_refused');
        assert.strictEqual(r.asked.length, 1, 'no second request: there is no sentence to fall back on');
        assert.deepStrictEqual(r.played, []);
    }

    const lines = [], kept = [], facts = [];
    const env = { TranscriptPanel: { addMessage: (kind, line) => lines.push(line) }, ActionConsole: { addEntry: () => {} } };
    const self = { _keepOnScreen: (line) => kept.push(line), _sayOwn: async (...a) => facts.push(a) };
    await call('_announceFailure', self, env, 'song');
    await call('_notifyAgent', self, env, 'Morning Light');
    await call('_speakCompletion', self, env, 'Evening');
    assert.deepStrictEqual(facts, [['song_refused'], ['song_ready', 'Morning Light'], ['track_ready', 'Evening']]);
    assert.ok(lines[0].includes("didn't go through") && lines[1].includes('Morning Light'), 'the screen lines stay');
    assert.deepStrictEqual(kept, [lines[0]], 'a refused song stays on screen until it is closed');

    // no answer from either model: a line, "Try again" with the same words, the microphone on again, nothing spoken
    const start = SRC.indexOf("if (data.type === 'error' && data.code === 'no_answer') {");
    assert.ok(start > 0, 'no_answer block not found');
    let depth = 0, end = start;
    for (let i = SRC.indexOf('{', start); i < SRC.length; i++) {
        if (SRC[i] === '{') depth++;
        else if (SRC[i] === '}' && --depth === 0) { end = i + 1; break; }
    }
    const chat = [], banners = [], resent = [], heard = [];
    const world = {
        data: { type: 'error', code: 'no_answer' }, text: 'what now', opts: { spoken: true },
        console: { error: () => {} }, TranscriptPanel: { removeThinking: () => {} }, FaceModule: { setMood: () => {} },
        StatusModule: { update: (state, label) => heard.push(label) },
    };
    const app = {
        _voiceActive: true, stt: { resume: () => heard.push('resume') }, callbacks: { onListening: () => heard.push('on') },
        addSystemMessage: (line) => chat.push(line),
        _showTTSErrorBanner: (...a) => banners.push(a),
        sendMessage: (...a) => resent.push(a),
    };
    new Function(...Object.keys(world), `for (;;) { ${SRC.slice(start, end)} break; }`.replace('continue;', 'break;'))
        .call(app, ...Object.values(world));
    assert.deepStrictEqual(chat, ['No answer came']);
    assert.strictEqual(banners[0][1], 'Try again');
    banners[0][2]();
    assert.deepStrictEqual(resent, [['what now', { spoken: true }]]);
    assert.deepStrictEqual(heard, ['READY', 'resume', 'on']);
    console.log('OK app-own-words');
})().catch((error) => { console.error('FAIL', error.message); process.exit(1); });
