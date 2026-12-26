// The tags that move the 3D character: which clip or movement a word means, and each tag run once.
//   node tests/js/character-moves.test.js
const assert = require('assert'), path = require('path');
const at = (f) => require('url').pathToFileURL(path.join(__dirname, '../..', f)).href;

(async () => {
    const calls = [];
    global.window = { MascotFullFace: { dance: (v) => { calls.push(['dance', v]); return { ok: true, note: 'd' }; },
        stopDance: () => { calls.push(['stop']); return { ok: true, note: 's' }; }, move: (v) => { calls.push(['move', v]); return { ok: true, note: 'm' }; } } };
    const a = await import(at('src/face/mascot/asked.js'));
    const m = await import(at('src/core/characterMoves.js'));
    const { runAppControl } = await import(at('src/core/appControl.js'));
    const all = () => true;
    assert.strictEqual(a.pickDance('funk', all), 'dance_funk_1');
    assert.strictEqual(a.pickDance('dance_slow_2', all), 'dance_slow_2');
    assert.strictEqual(a.pickDance('Hip-Hop', all, '', () => 0), 'dance_hiphop_1');
    assert.notStrictEqual(a.pickDance('', all, 'dance_lock_1', () => 0), 'dance_lock_1');
    assert.strictEqual(a.pickDance('funk', all, 'dance_funk_1'), 'dance_funk_1', 'the only one of a style may repeat');
    assert.strictEqual(a.pickDance('polka', all), '');
    assert.strictEqual(a.pickDance('funk', () => false), '');
    assert.strictEqual(a.moveBeat('Finger guns'), 'fingerGuns');
    assert.strictEqual(a.moveBeat('constructor'), '');

    const processed = new Set();
    m.runCharacterTags('Sure. [DANCE:funk]', { processed });
    m.runCharacterTags('Sure. [DANCE:funk] [MOVE:wave]', { processed });
    m.runCharacterTags('[DANCE_STOP]', { processed });
    assert.deepStrictEqual(calls, [['dance', 'funk'], ['move', 'wave'], ['stop']]);
    assert.strictEqual('a [DANCE] b [DANCE:slow][DANCE_STOP][MOVE:spin]'.replace(m.CHARACTER_TAGS, ''), 'a  b ');
    assert.strictEqual('a [MOVE] b [DANCE_STOP:now] [MOVED] [DANCER:x]'.replace(m.CHARACTER_TAGS, ''), 'a  b  [MOVED] [DANCER:x]');

    calls.length = 0;
    const r = await runAppControl('[DANCE] [MOVE:salute] [DANCE_STOP]', { character: m.character });
    assert.strictEqual(r.ok, true, r.why);
    assert.deepStrictEqual(calls, [['dance', ''], ['move', 'salute'], ['stop']]);

    window.MascotFullFace = { dance: () => null };
    const none = await runAppControl('[DANCE]', { character: m.character });
    assert.deepStrictEqual([none.ok, none.why], [false, 'the 3D character is not the face on screen']);
    const { MusicDance } = await import(at('src/face/mascot/music-dance.js'));
    const d = new MusicDance(), song = (track) => ({ active: true, track });
    d.hold();
    assert.deepStrictEqual([d._stillHeld(song('a')), d._stillHeld(song('a'))], [true, true], 'the same song stays stopped');
    assert.strictEqual(d._stillHeld(song('b')), false, 'the next song dances again');
    d.hold(); d._stillHeld(song('b'));
    assert.strictEqual(d._stillHeld(null), false, 'music off lets go');
    d.hold(); d.release();
    assert.strictEqual(d._stillHeld(song('b')), false, 'a new [DANCE] lets go');
    d.hold(); d.active = true; d._readTelemetry = () => song('b'); d._driveCapture = () => {}; d._loadLyrics = () => {};
    try { d.step(0.03, false, null); } catch (e) { /* the choreography past the gate needs a rig */ }
    assert.strictEqual(d.active, false, 'held: step() does not dance to the music');
    console.log('character-moves: all passed');
})().catch((e) => { console.error(e); process.exit(1); });
