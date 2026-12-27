// A button that changes what it does says so: its spoken name is right in both states.
//   node tests/js/button-names-follow.test.js
const assert = require('assert');
const fs = require('fs');
const path = require('path');

const PAGES = process.env.PAGES || path.join(__dirname, '..', '..', 'default-pages');
const page = (file) => fs.readFileSync(path.join(PAGES, file), 'utf8');

// the named function, from its first line to the closing brace with the same indent
function fn(file, name, indent) {
    const found = page(file).match(new RegExp(`\\n${indent}((?:async )?function ${name}\\([\\s\\S]*?\\n${indent}\\})\\n`));
    assert.ok(found, `${file}: ${name} not found`);
    return found[1];
}

const elements = {};
const element = (id) => elements[id] || (elements[id] = {
    name: null, textContent: '',
    classList: { add() {}, remove() {}, toggle() {} },
    setAttribute(key, value) { if (key === 'aria-label') this.name = value; },
});
const build = (code, name, fakes) => new Function(...Object.keys(fakes), `${code}\nreturn ${name};`)(...Object.values(fakes));

(async () => {
    // sing-along: both play buttons
    const audio = { paused: false };
    const icons = build(fn('sing-along.html', 'updatePlayIcon', ''), 'updatePlayIcon', { $: element, audio });
    icons();
    assert.deepStrictEqual([element('play').name, element('ts-play').name], ['Pause song', 'Pause track']);
    audio.paused = true;
    icons();
    assert.deepStrictEqual([element('play').name, element('ts-play').name], ['Play song', 'Play track']);

    // voice studio: the microphone button
    const studio = `var mediaRecorder, audioChunks, recordingSeconds, recordingInterval;
${fn('voice-studio.html', 'startRecording', '  ')}
${fn('voice-studio.html', 'stopRecording', '  ')}`;
    class Recorder { static isTypeSupported() { return false; } start() { this.state = 'recording'; } stop() {} }
    const both = build(studio, '[startRecording, stopRecording]', {
        $: element, showError() {}, formatTime: () => '0:00', setInterval: () => 1, clearInterval() {},
        MediaRecorder: Recorder, window: { MediaRecorder: Recorder },
        navigator: { mediaDevices: { getUserMedia: async () => ({ getTracks: () => [] }) } },
    });
    both[0]();
    await new Promise(setImmediate);
    assert.strictEqual(element('micBtn').name, 'Stop recording');
    both[1]();
    assert.strictEqual(element('micBtn').name, 'Record voice');

    // camera: the shutter while it is held for a video
    const CAM = {};
    let held;
    const shutter = `${fn('camera-capture.html', 'onShutterTouchStart', '')}
${fn('camera-capture.html', 'onShutterRelease', '')}`;
    const press = build(shutter, '[onShutterTouchStart, onShutterRelease]', {
        CAM, document: { getElementById: element }, toast() {}, setTimeout: (go) => { held = go; return 1; }, clearTimeout() {},
    });
    press[0]({ preventDefault() {} });
    held();
    assert.strictEqual(element('camShutter').name, 'Stop recording video');
    await press[1]({});
    assert.strictEqual(element('camShutter').name, 'Take photo');
    console.log('OK button-names-follow');
})().catch((error) => { console.error('FAIL', error.message); process.exit(1); });
