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

    const { SHAPES } = await import(at('src/face/mascot/hands.js'));
    const { SignLayer, SIGN_S, SIGN_OUT } = await import(at('src/face/mascot/signs.js'));
    const { makePose } = await import(at('src/face/mascot/pose.js'));
    assert.ok(Object.keys(a.SIGNS).includes('thumbsup'));
    for (const [word, s] of Object.entries(a.SIGNS)) {
        assert.ok(Object.hasOwn(SHAPES, s.shape), `${word}: no hand shape called ${s.shape}`);
        assert.strictEqual(a.signWord(word), word, 'a sign word is written the cleaned way');
        assert.ok(!Object.hasOwn(a.MOVES, word), `${word} is both a movement and a sign`);
    }
    for (const w of ['thumbs up', 'Thumbs-Up', 'thumbsup']) assert.strictEqual(a.signWord(w), 'thumbsup', w);
    assert.deepStrictEqual([a.signWord('polka'), a.signWord('constructor'), a.moveBeat('polka')], ['', '', '']);
    const layer = new SignLayer(), body = makePose();
    body.L_w = 1;                                   // a talking gesture under it
    assert.strictEqual(layer.step(0.1, body), body, 'no sign: the pose is untouched');
    layer.start('thumbsup');
    let shown; for (let k = 0; k < 20; k++) shown = layer.step(0.05, body);
    assert.deepStrictEqual([shown.R_w, shown.L_w, body.L_w], [1, 0, 1], 'the sign alone');
    assert.deepStrictEqual(Array.from(layer.fingers.x.slice(5), (v) => +v.toFixed(2)), SHAPES.thumb, 'fist closed, thumb out');
    for (let k = 0; k < (SIGN_S + SIGN_OUT) / 0.05; k++) layer.step(0.05, body);
    assert.deepStrictEqual([layer.on, layer.step(0.05, body) === body], [false, true], 'then back to normal');

    const processed = new Set();
    m.runCharacterTags('Sure. [DANCE:funk]', { processed });
    m.runCharacterTags('Sure. [DANCE:funk] [MOVE:wave]', { processed });
    m.runCharacterTags('[DANCE_STOP]', { processed });
    assert.deepStrictEqual(calls, [['dance', 'funk'], ['move', 'wave'], ['stop']]);
    assert.strictEqual('a [DANCE] b [DANCE:slow][DANCE_STOP][MOVE:spin]'.replace(m.CHARACTER_TAGS, ''), 'a  b ');
    assert.strictEqual('a [MOVE] b [DANCE_STOP:now] [MOVED] [DANCER:x]'.replace(m.CHARACTER_TAGS, ''), 'a  b  [MOVED] [DANCER:x]');

    const eye = () => { const c = new Set(); return { classList: { add: (x) => c.add(x), remove: (x) => c.delete(x), contains: (x) => c.has(x) } }; };
    const eyes = [eye(), eye()], happy = () => eyes.map((e) => e.classList.contains('happy'));
    const face = new SignLayer(() => eyes), pose = makePose();
    face.start('thumbsup'); face.step(1, pose);
    assert.deepStrictEqual(happy(), [true, true], 'pleased while the sign is up');
    face.step(SIGN_S, pose);
    assert.deepStrictEqual(happy(), [false, false], 'the face goes back');
    face.start('fist');
    assert.deepStrictEqual(happy(), [false, false], 'a fist is not a pleased sign');
    face.start('peace'); face.start('rock');
    assert.deepStrictEqual(happy(), [false, false], 'the next sign takes the face back');
    eyes[0].classList.add('happy'); face.start('highfive'); face.end();
    assert.deepStrictEqual(happy(), [true, false], 'a mood that was there before stays');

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
