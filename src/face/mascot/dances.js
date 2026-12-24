/**
 * The recorded dances (jambot-dances.glb, credit in NOTICE-dances.md): what each one is, which song it fits, how fast it is played.
 *
 *   bpm, beats   the tempo it was danced at and its length; every clip starts on the first beat of a bar and loops on one
 *   energy       0..1, how big the movement is
 *   feel         the feels (choreo.js FEEL) it is featured in with the whole body
 *   under        the feels in which it is only the body under the hands that perform the words
 */
export const CLIPS = {
  dance_lock_1: { bpm: 138, beats: 16, energy: 0.68, feel: ['hiphop', 'dance'] },
  dance_hiphop_1: { bpm: 138, beats: 16, energy: 0.28, feel: ['hiphop', 'dance'], under: ['rock', 'reggae'] },
  dance_hiphop_2: { bpm: 138, beats: 16, energy: 0.75, feel: ['hiphop', 'dance'] },
  dance_hiphop_3: { bpm: 138, beats: 16, energy: 0.45, feel: ['hiphop', 'dance'], under: ['rock'] },
  dance_hiphop_4: { bpm: 108, beats: 16, energy: 0.49, feel: ['hiphop', 'dance'], under: ['rock'] },
  dance_hiphop_5: { bpm: 108, beats: 16, energy: 0.54, feel: ['hiphop', 'dance'] },
  dance_hiphop_6: { bpm: 108, beats: 16, energy: 0.28, feel: ['hiphop', 'chill'], under: ['dance', 'reggae'] },
  dance_funk_1: { bpm: 108, beats: 16, energy: 0.46, feel: ['hiphop', 'dance'], under: ['rock'] },
  dance_groove_1: { bpm: 108, beats: 16, energy: 0.26, feel: ['dance', 'chill', 'reggae'], under: ['hiphop', 'rock'] },
  dance_jazz_1: { bpm: 108, beats: 16, energy: 0.5, feel: ['dance', 'chill'] },
  dance_slow_1: { bpm: 77, beats: 16, energy: 0.44, feel: ['hiphop', 'dance', 'chill', 'reggae'], under: ['rock'] },
  dance_slow_2: { bpm: 74.5, beats: 16, energy: 0.2, feel: ['chill', 'reggae'], under: ['hiphop', 'ballad', 'rock'] },
};
export const DANCES = Object.keys(CLIPS);

/** takes still inside jambot-mascot.glb that he was asked to stop doing: the engine does not load them, so nothing can start them */
export const RETIRED = ['dance_hiphop', 'dance_groove', 'dance_goofy'];

/** natural playback range: faster looks frantic, slower looks like slow motion */
const RATE = { min: 0.78, max: 1.3 };
const RATE_CHILL = { min: 0.75, max: 1.1 };

/**
 * How a dance is played to a song at `bpm`: the song's tempo is folded to the octave (x0.5, x1, x2) whose speed is closest to the
 * dance's own, then kept inside the natural range.  { rate, fold: dance beats per song beat, fits: it is on the beat at that rate }
 */
export function tempoOf(clip, bpm, style) {
  const nominal = (CLIPS[clip] || { bpm: 100 }).bpm, b = Math.min(200, Math.max(50, Number(bpm) || nominal));
  let rate = 1, fold = 1, err = Infinity;
  for (const m of [0.5, 1, 2]) { const e = Math.abs(Math.log((b * m) / nominal)); if (e < err) { err = e; rate = (b * m) / nominal; fold = m; } }
  const r = style === 'chill' ? RATE_CHILL : RATE, kept = Math.min(r.max, Math.max(r.min, rate));
  return { rate: kept, fold, fits: Math.abs(kept - rate) < 1e-6 };
}

/** [name, weight] of the dances that fit this moment. under: as the body below performing hands (calm to middling ones only) */
export function dancesFor(feel, energy, bpm, style, under) {
  if (energy < (under ? 0.12 : 0.32)) return [];      // a quiet moment: he nods and taps, only the hands' words may have a calm body under them
  const out = [];
  for (const n of DANCES) {
    const c = CLIPS[n]; if (!c.feel.includes(feel) && !(under && c.under && c.under.includes(feel))) continue;
    if (under && c.energy > (energy < 0.32 ? 0.32 : 0.6)) continue;
    if (!tempoOf(n, bpm, style).fits) continue;
    out.push([n, 0.15 + Math.max(0, 1 - Math.abs(c.energy - energy) * 1.6)]);
  }
  return out;
}
