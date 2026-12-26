/**
 * What a tag may ask the 3D character to do: [DANCE], [DANCE:style], [DANCE_STOP], [MOVE:name]. Names only, no engine,
 * so node can test it (tests/js/character-moves.test.js).
 */
import { DANCES } from './dances.js?v=2';
export { DANCES };

/** how long an asked dance lasts when nothing stops it */
export const ASKED_DANCE_S = 18;
export const DANCE_STYLES = ['hiphop', 'funk', 'groove', 'jazz', 'slow', 'lock'];

/** movement word -> the engine's beat (engine.js BEATS) */
export const MOVES = {
  wave: 'greet', bye: 'waveBye', salute: 'salute', spin: 'spin', laugh: 'laugh', proud: 'proud', point: 'pointUp',
  fingerguns: 'fingerGuns', airguitar: 'airGuitar', juggle: 'juggle', flex: 'ladderFlex', hero: 'hero', dizzy: 'dizzy',
};

const bare = (s) => String(s || '').trim().toLowerCase().replace(/[\s-]+/g, '');
export const danceWord = (s) => { const w = bare(s); return DANCES.includes(w) ? w : w.replace(/^hip_?hop$/, 'hiphop'); };
export const moveBeat = (s) => (Object.hasOwn(MOVES, bare(s)) ? MOVES[bare(s)] : '');

/** the clip to play: a named one, one of a style, or any; `last` is not picked twice running when there is another. '' = none. */
export function pickDance(want, usable, last = '', random = Math.random) {
  const w = danceWord(want);
  const pool = DANCES.filter((n) => (!w || n === w || n.startsWith(`dance_${w}_`)) && usable(n));
  const other = pool.filter((n) => n !== last);
  const from = other.length ? other : pool;
  return from.length ? from[Math.floor(random() * from.length)] : '';
}
