/**
 * Every movement the character has, read from the code that plays it (nothing is listed by hand here), as ids "<kind>:<name>".
 * from: { moves, hands, gestures, rests, clips (names in the glb files), dances (dances.js CLIPS), beats (engine.js BEATS), states }
 */
export const GROUPS = [
  { key: 'dance', title: 'Dances' }, { key: 'move', title: 'His own moves' }, { key: 'hand', title: 'Hand signs on words' },
  { key: 'clip', title: 'Reactions' }, { key: 'talk', title: 'Talking and standing' },
];
export const groupOf = (kind) => (kind === 'chain' ? 'clip' : kind === 'rest' || kind === 'state' ? 'talk' : kind);

export function listIds(from) {
  const out = [];
  const add = (kind, names) => { for (const n of names) out.push(kind + ':' + n); };
  const isDance = (n) => n.startsWith('dance_');
  add('dance', Object.keys(from.dances));
  add('dance', from.clips.filter((n) => isDance(n) && !from.dances[n]));
  add('move', Object.keys(from.moves));
  add('hand', Object.keys(from.hands));
  add('clip', from.clips.filter((n) => !isDance(n)));
  // a beat that only plays one clip is that clip; a chain, or a look without a clip, is a movement of its own
  add('chain', Object.keys(from.beats).filter((b) => from.beats[b].length !== 1 || !from.beats[b][0].clip));
  add('state', from.states);
  add('rest', Object.keys(from.rests));
  add('talk', Object.keys(from.gestures));
  return out;
}
export const STATES = ['idle', 'listening', 'thinking', 'speaking'];
