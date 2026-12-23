// What the performer (src/face/mascot/perform.js) will do on a song, line by line: words, gesture, hand, strike time.
//   node tools/face-mascot/plan-dump.mjs <lyrics-<slug>.json> [cues-<slug>.json] [--style hiphop] [--summary | --json]
import fs from 'node:fs';
import { normalizeLyricTrack } from '../../src/face/mascot/music-dance.js';
import { planSong } from '../../src/face/mascot/perform.js';
import { readCues } from '../../src/face/mascot/song-context.js';

const args = process.argv.slice(2), si = args.indexOf('--style'), style = si >= 0 ? args.splice(si, 2)[1] : '', sum = args.includes('--summary'), js = args.includes('--json');
const [lyr, cue] = args.filter((a) => !a.startsWith('--'));
if (!lyr) { console.error('usage: plan-dump.mjs <lyrics.json> [cues.json] [--style s] [--summary | --json]'); process.exit(2); }
const track = normalizeLyricTrack(JSON.parse(fs.readFileSync(lyr, 'utf8')));
if (!track) { console.error('no usable word timings in ' + lyr); process.exit(1); }
const cues = cue ? readCues(JSON.parse(fs.readFileSync(cue, 'utf8'))) : null, t = performance.now(), plan = planSong(track, { cues, style }), ms = performance.now() - t;
if (js) { console.log(JSON.stringify(plan)); process.exit(0); }
const E = plan.events.filter((e) => e.why !== 'pause'), by = {}, mean = E.filter((e) => e.why !== 'flow' && e.why !== 'held').length;
for (const e of E) by[e.g] = (by[e.g] || 0) + 1;
console.log(`${plan.delivery}, ${plan.rate.toFixed(1)} words/s, ${track.lines.length} lines, ${E.length} strokes (${mean} by meaning, ${E.length - mean} delivery), ${Object.keys(by).length} different gestures, planned in ${ms.toFixed(1)} ms`);
console.log(Object.entries(by).sort((a, b) => b[1] - a[1]).map(([g, n]) => g + ' ' + n).join(', '));
if (!sum) { const rows = track.lines.filter((l) => l.words.length).sort((a, b) => a.t0 - b.t0); for (let i = 0; i < rows.length; i++) {
  const L = plan.lines[i]; console.log(`\n${L.t0.toFixed(2)} ${L.hook ? '* ' : '  '}${rows[i].text}`);
  for (const e of plan.events) if (e.line === i) console.log(`   ${e.h.toFixed(2)}  ${e.g.padEnd(11)} ${HANDSIDE(e)}  ${e.word ? '"' + e.word + '"' : ''}  (${e.why}) ${e.pul.length ? 'bounces ' + e.pul.map((p) => p.t.toFixed(2)).join(' ') : ''}`);
} }
function HANDSIDE(e) { return e.m > 0 ? 'left ' : 'right'; }
