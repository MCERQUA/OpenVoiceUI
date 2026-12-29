// Exercise the real voice settings with an account preference on a stub server.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const panelFile = path.resolve(__dirname, '../../src/ui/settings/SettingsPanel.js');
const toggle = { addEventListener(type, fn) { this[type] = fn; } };
const status = {};
const preview = { hidden: false };
const controls = { 'reply-text-only': toggle, 'reply-mode-status': status, 'voice-preview-section': preview };
let saved = false;
let fail = false;
const calls = [];
const context = {
    window: {},
    document: { getElementById: id => controls[id] },
    async fetch(url, opts = {}) {
        calls.push([opts.method || 'GET', url, opts.body]);
        if (fail) return { ok: false };
        if (opts.method === 'PUT') saved = JSON.parse(opts.body).text_only;
        return { ok: true, json: async () => ({ text_only: saved }) };
    },
};
vm.runInNewContext(fs.readFileSync(panelFile, 'utf8'), context);
const panel = context.window.SettingsPanel;

(async () => {
    for (const html of [panel.renderVoicePanel(), panel.renderFullPanel()]) {
        assert.ok(html.includes('Replies as text only'));
        assert.ok(html.includes('id="reply-text-only"'));
        assert.ok(html.includes('id="voice-preview-root"'));
        assert.doesNotMatch(html, /id="voice-preview-section"[^>]*hidden/);
    }
    await panel.attachReplyMode();
    assert.equal(toggle.checked, false);
    toggle.checked = true;
    await toggle.change();
    assert.deepEqual(calls, [
        ['GET', '/api/tts/replies', undefined],
        ['PUT', '/api/tts/replies', '{"text_only":true}'],
    ]);
    assert.equal(preview.hidden, false, 'Turning off spoken replies must leave manual samples available');
    saved = false; // Agent changed the account setting while the panel was closed.
    await panel.attachReplyMode();
    assert.equal(toggle.checked, false);
    assert.equal(preview.hidden, false);
    fail = true;
    toggle.checked = true;
    await toggle.change();
    assert.equal(toggle.checked, false);
    assert.match(status.textContent, /could not save/i);
    await panel.attachReplyMode();
    assert.equal(toggle.disabled, true);
    assert.match(status.textContent, /could not load/i);
})().catch(error => { console.error(error); process.exitCode = 1; });
