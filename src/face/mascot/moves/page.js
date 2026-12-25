/**
 * The movement list: every movement of the 3D character, played on demand, with what it should look like, when he does it,
 * and a mark (good / needs fixing + a note) saved on the server.
 *
 * It mounts the real face (MascotFullFace.js, which the hosting page loads as a classic script) on the app's own eyes-and-mouth
 * markup, and drives it through MascotFullFace.demo(). The catalogue comes from the movement code itself (catalog.js).
 *
 * Marks: canvas data file MARKS_FILE, one JSON object { updated, marks: { "<kind>:<name>": { verdict: "good"|"fix"|"", note, name, group, at } } }.
 * Saving is marks.js: only what changed is sent, and the server merges it. Nothing is kept in the browser.
 */
import { MOVES, FEEL } from '../choreo.js?v=10';
import { HANDS } from '../hands.js?v=9';
import { GESTURES, RESTS } from '../acting.js?v=6';
import { CLIPS } from '../dances.js?v=2';
import { CONCEPTS, IDIOMS } from '../lyric-words.js?v=3';
import { STYLE } from '../perform.js?v=13';
import { NOTES } from './notes.js';
import { GROUPS, groupOf, listIds, nextIn, STATES } from './catalog.js';
import { createMarks, saveLine } from './marks.js';

export const MARKS_FILE = 'mascot-move-marks.json';
const API = '/api/canvas/data/' + MARKS_FILE;
const DEG = Math.PI / 180;

// ── the face's own markup (the same elements the app puts on screen; a test compares them) ──
const EYE = (side) => `<div class="eye ${side}-eye" id="${side}-eye"><div class="eye-white"><div class="pupil-container" id="${side}-pupil-container"><div class="pupil"></div></div></div><div class="eyelid-top"></div><div class="eyelid-bottom"></div><div class="eye-cap-top"></div></div>`;
export const FACE_HTML = `<div class="face-container"><div class="face-box" id="face-box"><div class="eyes-container">${EYE('left')}${EYE('right')}</div><div class="mouth-container"><canvas id="waveform-canvas"></canvas></div></div></div>`;

const HTML = `
<div class="jm">
  <section class="jm-left">
    <div class="jm-pin">
    <div class="jm-stage">
      ${FACE_HTML}
      <span class="status-dot" id="status-dot" hidden></span>
      <div class="jm-drag" aria-label="Drag sideways to turn him"></div>
      <div class="jm-loading">Loading the character</div>
      <div class="jm-views">
        <button data-view="front">Front</button><button data-view="side">Side</button><button data-view="back">Back</button><button data-view="hands" aria-pressed="false">Hands</button>
      </div>
    </div>
      <div class="jm-marks">
        <button data-verdict="good" aria-pressed="false" disabled>Good</button>
        <button data-verdict="fix" aria-pressed="false" disabled>Needs fixing</button>
      </div>
      <div class="jm-trouble" role="alert" hidden><span></span><button data-retry>Try again</button></div>
    </div>
    <div class="jm-now">
      <h1 class="jm-name">Movements</h1>
      <p class="jm-looks"></p>
      <div class="jm-transport">
        <button data-go="prev">Previous</button><button data-go="play" class="jm-primary">Play</button><button data-go="next">Next</button>
      </div>
      <textarea class="jm-note" rows="2" maxlength="600" placeholder="Note: what looks wrong?" aria-label="Note about this movement" disabled></textarea>
      <p class="jm-saved" role="status"></p>
    </div>
  </section>
  <section class="jm-right">
    <dl class="jm-when"><dt>When he does it</dt><dd></dd></dl>
    <div class="jm-options">
      <div class="jm-row" data-speeds><span>Speed</span><button data-speed="1" aria-pressed="true">100%</button><button data-speed="0.5" aria-pressed="false">50%</button><button data-speed="0.25" aria-pressed="false">25%</button><button data-loop aria-pressed="true">Loop</button></div>
      <label class="jm-row jm-tempo"><span>Beat <b></b></span><input type="range" min="60" max="180" step="1" value="104"></label>
    </div>
    <input class="jm-search" type="search" placeholder="Search movements" aria-label="Search movements">
    <div class="jm-row jm-filters">
      <button data-filter="all" aria-pressed="true">All <b></b></button><button data-filter="fix" aria-pressed="false">Needs fixing <b></b></button><button data-filter="good" aria-pressed="false">Good <b></b></button><button data-filter="open" aria-pressed="false">Not checked <b></b></button>
    </div>
    <div class="jm-list"></div>
  </section>
</div>`;

const PARTS = { low: 'quiet parts', mid: 'normal parts', high: 'big parts', sing: 'sung parts' };
const FEELS = { hiphop: 'hip-hop', rock: 'rock', dance: 'pop and dance', chill: 'chill', reggae: 'reggae', ballad: 'ballads' };
const and = (l) => (l.length < 2 ? l.join('') : l.slice(0, -1).join(', ') + ' and ' + l[l.length - 1]);
const REACTION_WHEN = {
  greet: 'when the character is first shown', listen: 'sometimes as he starts listening to you', think: 'sometimes while he is thinking',
  words: 'while talking, when the words call for it', ambient: 'now and then while he waits', still: 'after about half a minute of nothing', doze: 'after about a minute of nothing',
  wake: 'when he is woken from dozing', click: 'when you tap or click him', glance: 'now and then while he waits',
};

/** what the code itself says about when a movement happens */
export function whenFromCode(id, beats, reactions) {
  const [kind, name] = [id.slice(0, id.indexOf(':')), id.slice(id.indexOf(':') + 1)], out = [];
  if (kind === 'move') {
    const uses = [];
    for (const f of Object.keys(FEEL)) { const parts = Object.keys(FEEL[f]).filter((p) => FEEL[f][p].includes(name)); if (parts.length) uses.push((FEELS[f] || f) + ' (' + and(parts.map((p) => PARTS[p])) + ')'); }
    if (uses.length) out.push('While he dances between sung words, in ' + uses.join('; ') + '.');
  } else if (kind === 'dance') {
    const c = CLIPS[name];
    if (!c) out.push('Nothing in the app picks this old recording now.');
    else {
      out.push('Music: ' + and(c.feel.map((f) => FEELS[f] || f)) + ', danced at ' + c.bpm + ' beats a minute (songs near that speed, or half or double it).');
      if (c.under) out.push('Also only as the body under his hand signs in ' + and(c.under.map((f) => FEELS[f] || f)) + '.');
    }
  } else if (kind === 'hand') {
    const concepts = Object.keys(CONCEPTS).filter((k) => CONCEPTS[k].g.includes(name));
    for (const k of concepts) {
      const words = CONCEPTS[k].words.concat(Object.keys(IDIOMS).filter((i) => IDIOMS[i] === k)).map((w) => (w === 'push-it' ? 'push it' : w));
      out.push('Sung or rapped words: ' + [...new Set(words)].slice(0, 14).join(', ') + (words.length > 14 ? ' and more' : '') + '.');
    }
    const uses = [];
    for (const [d, s] of Object.entries(STYLE)) {
      const where = [['flow', 'between meaningful words'], ['hook', 'in choruses'], ['long', 'on long held words'], ['rest', 'in pauses']].filter(([k]) => s[k].includes(name)).map((x) => x[1]);
      if (where.length) uses.push((d === 'sing' ? 'singing' : d === 'rap' ? 'rapping' : d + ' songs') + ' (' + and(where) + ')');
    }
    if (uses.length) out.push('Without a word of its own: ' + uses.join('; ') + '.');
    if (!concepts.length && !uses.length) out.push('No word or song style picks this now.');
  } else if (kind === 'clip' || kind === 'chain') {
    const mine = kind === 'chain' ? [name] : Object.keys(beats).filter((b) => beats[b].some((s) => s.clip === name));
    const why = Object.keys(reactions).filter((r) => reactions[r].beats.some((b) => mine.includes(b)) && r !== 'words').map((r) => REACTION_WHEN[r] || r);
    if (why.length) out.push(why.join('; ').replace(/^./, (c) => c.toUpperCase()) + '.');
  }
  return out;
}

async function css(urls) {
  const texts = await Promise.all(urls.map((u) => fetch(u, { cache: 'no-cache' }).then((r) => (r.ok ? r.text() : '')).catch(() => '')));
  const s = document.createElement('style'); s.textContent = texts.join('\n'); document.head.appendChild(s);
}

export async function mount(root) {
  await css(['/src/styles/theme-dark.css', '/src/styles/face.css', '/src/face/mascot/moves/page.css']);
  root.innerHTML = HTML;
  const $ = (s) => root.querySelector(s), $$ = (s) => [...root.querySelectorAll(s)];
  const face = window.MascotFullFace;

  const ui = { sel: '', filter: 'all', q: '', loop: true, speed: 1, playing: false, bpm: 104, ownBpm: false, yaw: 0, hands: false };
  let demo = null, ids = [], beats = {}, reactions = {};

  // ── the music he hears (silent): a steady beat, published the way the app's visualizer publishes it ──
  const tel = (window.__musicTelemetry = { active: false });
  const music = { on: false, t: 0, beat: 0, count: 0, bow: false };
  function beatClock(dt) {
    if (!music.on) { tel.active = false; return; }
    music.t += dt; if (music.t > 500) music.t = 10;
    const before = Math.floor(music.beat); music.beat += dt * ui.bpm / 60;
    const hit = Math.floor(music.beat) !== before; if (hit) music.count++;
    Object.assign(tel, {
      active: true, track: '', meta: {}, bass: 0.5, subBass: 0.4, lowMid: 0.3, mid: 0.3, highMid: 0.2, treble: 0.2, fullBass: 0.5,
      energy: 0.42, isBeat: hit, beatCount: music.count, bpm: ui.bpm, currentTime: music.t,
      // the closing bow reads how long the song still has: give it an ending that comes round again and again
      duration: music.bow ? music.t + Math.max(0.05, 3.3 - (music.t % 4.4)) : 600,
    });
  }

  // ── playing ──
  const once = { len: 0, age: 0 };       // of a movement that ends by itself (len 0 = it goes on as long as it is left)
  const eyes = () => [$('#left-eye'), $('#right-eye')];
  function appState(s) {
    $('#status-dot').classList.toggle('speaking', s === 'speaking');
    for (const e of eyes()) { e.classList.toggle('listening', s === 'listening'); e.classList.toggle('thinking', s === 'thinking'); }
  }
  function start(id) {
    if (!demo) return;
    const kind = id.slice(0, id.indexOf(':')), name = id.slice(kind.length + 1);
    once.len = 0; once.age = 0; ui.playing = true;
    music.on = kind === 'dance' || kind === 'move' || kind === 'hand';
    music.bow = id === 'move:bow';
    if (!ui.ownBpm) ui.bpm = (kind === 'dance' && CLIPS[name] && Math.round(CLIPS[name].bpm)) || (kind === 'dance' ? 100 : 104);
    const as = kind === 'talk' ? (name === 'chin' ? 'thinking' : 'speaking') : kind === 'state' ? name : 'idle';
    appState(as);
    if (demo.info().state !== as) {      // he notices the change on his next frame, and drops what he is doing when he does: play after that
      demo.speed(ui.speed); requestAnimationFrame(() => { if (ui.sel === id && ui.playing) start(id); }); paint(); return;
    }
    if (music.on) { if (!tel.active) beatClock(0); demo.move(kind === 'dance' ? 'cap:' + name : kind === 'hand' ? 'g:' + name : name); } else {
      tel.active = false;
      if (kind === 'clip') once.len = demo.clip(name);
      else if (kind === 'chain') once.len = demo.beat(name);
      else if (kind === 'talk') demo.gesture(name);
      else if (kind === 'rest') demo.rest(name);
      else demo.stop();
    }
    if (name === 'idle_breathe') once.len = 0;
    demo.speed(ui.speed);
    paint();
  }
  function pause() { ui.playing = false; demo.speed(0); paint(); }
  function resume() {
    if (once.len && once.age >= once.len) return start(ui.sel);
    ui.playing = true; demo.speed(ui.speed); paint();
  }
  function before(dt) {
    beatClock(dt);
    if (!once.len || !ui.playing || once.age >= once.len) return;
    once.age += dt;
    if (once.age >= once.len) {
      const id = ui.sel;
      setTimeout(() => { if (ui.sel !== id) return; if (ui.loop) start(id); else { ui.playing = false; paint(); } }, 350);
    }
  }

  // ── seeing him ──
  function view() {
    if (demo) demo.view({ yaw: ui.yaw, hands: ui.hands });
    $('[data-view="hands"]').setAttribute('aria-pressed', String(ui.hands));
  }
  for (const b of $$('[data-view]')) b.addEventListener('click', () => {
    const v = b.dataset.view;
    if (v === 'hands') ui.hands = !ui.hands;
    else ui.yaw = v === 'front' ? 0 : v === 'back' ? Math.PI : (Math.abs(ui.yaw - 90 * DEG) < 0.01 ? -90 : 90) * DEG;      // Side again = the other side
    view();
  });
  let drag = null;
  const pad = $('.jm-drag');
  pad.addEventListener('pointerdown', (e) => { drag = { x: e.clientX, yaw: ui.yaw }; pad.setPointerCapture(e.pointerId); });
  pad.addEventListener('pointermove', (e) => { if (drag) { ui.yaw = drag.yaw + (e.clientX - drag.x) * 0.014; view(); } });
  for (const ev of ['pointerup', 'pointercancel']) pad.addEventListener(ev, () => { drag = null; });

  // ── marks on the server (marks.js holds what is not confirmed yet) ──
  const askToken = () => { if (window.parent !== window) window.parent.postMessage({ type: 'canvas-action', action: 'request-auth-token' }, location.origin); };
  async function request(method, body, { signal, keepalive } = {}) {
    const url = method === 'POST' ? API + '?merge=1' : API;
    const opt = (token) => ({ method, cache: 'no-store', credentials: 'same-origin', body, signal, keepalive, headers: { ...(body ? { 'Content-Type': 'application/json' } : {}), ...(token ? { Authorization: 'Bearer ' + token } : {}) } });
    let r = await fetch(url, opt(window._canvasAuthToken));
    if (r.status === 401) { askToken(); await new Promise((res) => setTimeout(res, 900)); r = await fetch(url, opt(window._canvasAuthToken)); if (r.status === 401) r = await fetch(url, opt(null)); }
    if (!r.ok) throw new Error('refused');
    return r.json();
  }
  let painted = false;
  const store = createMarks({ request, changed: () => { if (painted) { paint(); list(); } } });
  const about = (id) => ({ name: nameOf(id), group: (GROUPS.find((g) => g.key === groupOf(id.split(':')[0])) || {}).title });
  let noteT = null, noteFor = '';
  function flushNote() {
    if (!noteT) return;
    clearTimeout(noteT); noteT = null;
    store.set(noteFor, { note: $('.jm-note').value.trim() }, about(noteFor));
  }
  $('.jm-note').addEventListener('input', () => { noteFor = ui.sel; clearTimeout(noteT); noteT = setTimeout(flushNote, 700); });
  $('.jm-note').addEventListener('blur', flushNote);
  for (const b of $$('[data-verdict]')) b.addEventListener('click', () => {
    const id = ui.sel, v = b.dataset.verdict;
    if (!id) return;
    flushNote();
    // tapping the mark that is already saved takes it off again (a second tap while it is still being saved does not)
    store.set(id, { verdict: store.of(id).verdict === v && !store.isPending(id, 'verdict') ? '' : v }, about(id));
  });
  $('[data-retry]').addEventListener('click', () => store.retry());
  const going = () => { flushNote(); store.leave(); };
  window.addEventListener('pagehide', going);
  document.addEventListener('visibilitychange', () => { if (document.visibilityState === 'hidden') going(); });
  window.addEventListener('beforeunload', (e) => { flushNote(); const s = store.state(); if (s.waiting && s.failed) { e.preventDefault(); e.returnValue = ''; } });

  // ── the list ──
  const verdict = (id) => store.of(id).verdict;
  const nameOf = (id) => (NOTES[id] ? NOTES[id][0] : id.slice(id.indexOf(':') + 1) + ' (no description yet)');
  const looksOf = (id) => (NOTES[id] ? NOTES[id][1] : '');
  const whenOf = (id) => [...whenFromCode(id, beats, reactions), NOTES[id] && NOTES[id][2]].filter(Boolean).join(' ') || (demo ? 'Nothing in the app plays this now.' : '');
  const ordered = () => GROUPS.flatMap((g) => ids.filter((id) => groupOf(id.split(':')[0]) === g.key));      // the whole list, top to bottom
  const shown = () => ordered().filter((id) => {
    const f = ui.filter, v = verdict(id);
    if (f === 'fix' && v !== 'fix') return false; if (f === 'good' && v !== 'good') return false; if (f === 'open' && v) return false;
    const q = ui.q.trim().toLowerCase();
    return !q || (nameOf(id) + ' ' + looksOf(id) + ' ' + whenOf(id) + ' ' + id).toLowerCase().includes(q);
  });
  function list() {
    const box = $('.jm-list'), rows = shown(), frag = document.createDocumentFragment();
    for (const g of GROUPS) {
      const mine = rows.filter((id) => groupOf(id.split(':')[0]) === g.key); if (!mine.length) continue;
      const h = document.createElement('h2'); h.textContent = g.title + ' (' + mine.length + ')'; frag.appendChild(h);
      for (const id of mine) {
        const b = document.createElement('button'), v = verdict(id);
        b.className = 'jm-item'; b.dataset.id = id; b.setAttribute('aria-current', String(id === ui.sel));
        const n = document.createElement('span'); n.textContent = nameOf(id); b.appendChild(n);
        if (v) { const t = document.createElement('em'); t.className = v; t.textContent = v === 'fix' ? 'Needs fixing' : 'Good'; b.appendChild(t); }
        frag.appendChild(b);
      }
    }
    if (!rows.length) { const p = document.createElement('p'); p.textContent = ids.length ? 'Nothing matches.' : 'Loading'; frag.appendChild(p); }
    box.replaceChildren(frag);
    const count = { all: ids.length, fix: ids.filter((i) => verdict(i) === 'fix').length, good: ids.filter((i) => verdict(i) === 'good').length };
    count.open = count.all - count.fix - count.good;
    for (const b of $$('[data-filter]')) { b.querySelector('b').textContent = count[b.dataset.filter]; b.setAttribute('aria-pressed', String(b.dataset.filter === ui.filter)); }
  }
  function paint() {
    const id = ui.sel;
    if (id) { $('.jm-name').textContent = nameOf(id); $('.jm-looks').textContent = looksOf(id); $('.jm-when dd').textContent = whenOf(id); }
    const m = store.of(id), st = store.state(), line = saveLine(st);
    for (const b of $$('[data-verdict]')) { b.disabled = !st.loaded || !id; b.setAttribute('aria-pressed', String(m.verdict === b.dataset.verdict)); }
    const note = $('.jm-note');
    note.disabled = !st.loaded || !id;
    if (document.activeElement !== note && !noteT) note.value = m.note;
    $('.jm-saved').textContent = line.bad ? '' : line.text;
    $('.jm-trouble').hidden = !line.bad; $('.jm-trouble span').textContent = line.bad ? line.text : '';
    $('[data-go="play"]').textContent = ui.playing ? 'Pause' : 'Play';
    for (const b of $$('[data-speed]')) b.setAttribute('aria-pressed', String(+b.dataset.speed === ui.speed));
    $('[data-loop]').setAttribute('aria-pressed', String(ui.loop));
    $('.jm-tempo input').value = ui.bpm; $('.jm-tempo b').textContent = ui.bpm;
    for (const b of $$('.jm-item')) b.setAttribute('aria-current', String(b.dataset.id === id));
  }
  function select(id) {
    flushNote();
    ui.sel = id;
    $('.jm-note').value = store.of(id).note;
    start(id); paint();
  }
  function step(d) {
    const id = nextIn(ordered(), shown(), ui.sel, d); if (!id) return;
    select(id);
    const el = $('.jm-item[aria-current="true"]'); if (el && window.matchMedia('(min-width: 900px)').matches) el.scrollIntoView({ block: 'nearest' });
  }
  $('.jm-list').addEventListener('click', (e) => { const b = e.target.closest('.jm-item'); if (b) select(b.dataset.id); });
  $('[data-go="prev"]').addEventListener('click', () => step(-1));
  $('[data-go="next"]').addEventListener('click', () => step(1));
  $('[data-go="play"]').addEventListener('click', () => { if (!demo) return; if (!ui.sel) return step(1); if (ui.playing) pause(); else resume(); });
  for (const b of $$('[data-speed]')) b.addEventListener('click', () => { ui.speed = +b.dataset.speed; if (demo && ui.playing) demo.speed(ui.speed); paint(); });
  $('[data-loop]').addEventListener('click', () => { ui.loop = !ui.loop; paint(); });
  $('.jm-tempo input').addEventListener('input', (e) => { ui.bpm = +e.target.value; ui.ownBpm = true; paint(); });
  $('.jm-search').addEventListener('input', (e) => { ui.q = e.target.value; list(); });
  for (const b of $$('[data-filter]')) b.addEventListener('click', () => { ui.filter = b.dataset.filter; list(); });

  // ── the face's own small life (in the app: FaceModule and WaveformModule) ──
  const wave = $('#waveform-canvas'); wave.width = 200; wave.height = 80;
  const ctx = wave.getContext('2d'); let amp = 0, phase = 0;
  (function mouth() {
    requestAnimationFrame(mouth);
    const talking = $('#status-dot').classList.contains('speaking');
    const to = !ui.playing ? amp : talking ? 0.25 + 0.3 * Math.abs(Math.sin(phase * 0.9)) : window.__mascotSingAmp || 0;
    amp += (to - amp) * 0.25; if (ui.playing) phase += 0.3;
    ctx.clearRect(0, 0, 200, 80); ctx.strokeStyle = '#00ffff'; ctx.lineWidth = 2.5; ctx.lineCap = 'round'; ctx.beginPath();
    for (let x = 0; x <= 200; x += 4) { const y = 40 + Math.sin(x * 0.11 + phase) * Math.sin(x * 0.047 - phase * 0.6) * Math.sin((x / 200) * Math.PI) * 34 * amp; if (x) ctx.lineTo(x, y); else ctx.moveTo(x, y); }
    ctx.stroke();
  })();
  (function blink() { setTimeout(() => { for (const e of eyes()) e.classList.add('blinking'); setTimeout(() => { for (const e of eyes()) e.classList.remove('blinking'); }, 150); blink(); }, 2000 + Math.random() * 4000); })();

  // ── start ──
  // the list does not wait for him: everything the code and the descriptions name is there at once, and stays if he cannot be shown
  ids = listIds({ moves: MOVES, hands: HANDS, gestures: GESTURES, rests: RESTS, dances: CLIPS, clips: [], beats: {}, states: STATES });
  ids.push(...Object.keys(NOTES).filter((k) => /^(clip|chain|dance):/.test(k) && !ids.includes(k)));
  painted = true; list(); paint(); store.load();
  root.jm = { ui, select, ids: () => ids.slice(), marks: () => store.all(), loaded: () => store.state().loaded };      // for the page's tests
  const loading = $('.jm-loading');
  const wait = (ms) => new Promise((r) => setTimeout(r, ms));
  try {
    face.start($('.face-box'), { motion: true });
    for (let i = 0; ; i++) {
      const s = face._state();
      if (s.status === 'running') break;
      if (s.status === 'fallback' || i > 400) throw new Error(s.error || 'no start');
      await wait(150);
    }
    demo = face.demo({ before });
    demo.speed(1);
    view();
    const fill = () => {
      const c = demo.catalog(); beats = c.beats; reactions = c.reactions;
      ids = listIds({ moves: MOVES, hands: HANDS, gestures: GESTURES, rests: RESTS, dances: CLIPS, clips: c.clips, beats, states: STATES });
      return c.clips;
    };
    // the recorded dances arrive a moment after him
    for (let i = 0; i < 100 && !Object.keys(CLIPS).every((n) => fill().includes(n)); i++) await wait(200);
    fill(); list();
    loading.hidden = true;
    root.jm.demo = demo;
    if (ui.sel) select(ui.sel); else select(ids.includes('clip:greet') ? 'clip:greet' : ids[0]);
  } catch (e) {
    console.warn('[moves] the character did not start', e);
    loading.textContent = 'He could not be shown here. The list and your marks still work.';
    $('.jm-stage').classList.add('jm-off');      // no stand-in face, and no controls for a character who is not there
    for (const el of $$('[data-go="play"], [data-speeds] button, .jm-tempo input')) el.disabled = true;
    if (!ui.sel) select(ids[0]); else paint();
  }
  root.dataset.ready = '1';
}
