/**
 * What a tag may ask the 3D character to do: [DANCE], [DANCE:style], [DANCE_STOP], [MOVE:name]. Names only, no engine,
 * so node can test it (tests/js/character-moves.test.js).
 */
import { DANCES } from './dances.js?v=2';
import { SHAPES } from './hands.js?v=9';
export { DANCES };

/** how long an asked dance lasts when nothing stops it */
export const ASKED_DANCE_S = 18;
export const DANCE_STYLES = ['hiphop', 'funk', 'groove', 'jazz', 'slow', 'lock'];

/** movement word -> the engine's beat (engine.js BEATS) */
export const MOVES = {
  wave: 'greet', bye: 'waveBye', salute: 'salute', spin: 'spin', laugh: 'laugh', proud: 'proud', point: 'pointUp',
  fingerguns: 'fingerGuns', airguitar: 'airGuitar', juggle: 'juggle', flex: 'ladderFlex', hero: 'hero', dizzy: 'dizzy',
};

/**
 * hand sign word -> what it looks like: `shape` = finger shape (hands.js SHAPES), `at` = the right hand from its shoulder (metres, x outward,
 * y up, z forward), `el` = elbow out, `n` = where the palm faces, `d` = where the fingers point (Pose units, pose.js). Beside the monitor, never before it.
 */
const SHOWN = { at: [0.14, -0.04, 0.3], el: 0.4, n: [0, 0, 1], d: [0.1, 1, -0.75] };      // held up, palm to the person
export const SIGNS = {
  thumbsup: { pleased: true, shape: 'thumb', at: [0.07, -0.1, 0.36], el: 0.35, n: [-0.5, 0, -0.85], d: [-0.85, 0.05, 0.5] },
  peace: { ...SHOWN, pleased: true, shape: 'two', n: [-0.3, 0, 1], d: [-0.15, 1, -0.75] },
  rock: { ...SHOWN, shape: 'horns' },
  callme: { ...SHOWN, pleased: true, shape: 'phone' },
  highfive: { ...SHOWN, pleased: true, shape: 'open' },
  fist: { ...SHOWN, shape: 'fist' },
};

const bare = (s) => String(s || '').trim().toLowerCase().replace(/[\s-]+/g, '');
export const danceWord = (s) => { const w = bare(s); return DANCES.includes(w) ? w : w.replace(/^hip_?hop$/, 'hiphop'); };
export const moveBeat = (s) => (Object.hasOwn(MOVES, bare(s)) ? MOVES[bare(s)] : '');
export const signWord = (s) => (Object.hasOwn(SIGNS, bare(s)) ? bare(s) : '');

/** write a sign into an empty pose: the right hand only (curl and point as hands.js H() reads them off a shape) */
export function signPose(o, word) {
  const s = SIGNS[word], c = SHAPES[s.shape], pt = c[0] < 0 && c[1] > 0.5 ? 1 : 0;
  return Object.assign(o, { R_w: 1, R_x: s.at[0], R_y: s.at[1], R_z: s.at[2], R_el: s.el, R_nx: s.n[0], R_ny: s.n[1], R_nz: s.n[2], R_dx: s.d[0], R_dy: s.d[1], R_dz: s.d[2],
    R_pt: pt, R_cu: pt ? 0.95 : (c[0] + c[1] + c[2] + c[3]) / 4, R_sh: s.shape });
}

/** the clip to play: a named one, one of a style, or any; `last` is not picked twice running when there is another. '' = none. */
export function pickDance(want, usable, last = '', random = Math.random) {
  const w = danceWord(want);
  const pool = DANCES.filter((n) => (!w || n === w || n.startsWith(`dance_${w}_`)) && usable(n));
  const other = pool.filter((n) => n !== last);
  const from = other.length ? other : pool;
  return from.length ? from[Math.floor(random() * from.length)] : '';
}
