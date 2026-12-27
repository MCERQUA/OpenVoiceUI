/**
 * Performer: JamBot as the one who raps or sings the song that is playing.
 *
 * planSong() reads the whole song once, before it plays: every line's words with their real times. It finds the words that carry
 * the line (what they mean, how long they are held, whether they end or rhyme the line, whether they fall on a strong beat) and
 * gives them a gesture (lyric-words.js says what a word means, hands.js what that looks like). Words without a meaning for the
 * hands get the delivery: a rapper's chops, a singer's open arm. Then it keeps the plan like a performer would: a line that comes
 * back gets exactly the gestures it had the first time, a verse does not repeat itself, hands and size change from line to line.
 * The plan depends on the song only, so the same song is always performed the same way.
 *
 * The Performer plays the plan as a pure function of the song time: the hand winds up before the word, lands ON its stressed
 * syllable, bounces on the words that follow, holds, and flows on. The beat only moves the body under it.
 *
 * Without word timings (or with guessed ones) nothing is matched to words: live() lets the audible voice trigger delivery only.
 */
import { makePose, zero, mix } from './pose.js?v=6';
import { HANDS, OFF, FingerLayer, clapOpen, clapLag, snapAt, stackAt, onBeat } from './hands.js?v=9';
import { CONCEPTS, LIGHT, conceptOf, grave, idiomAt, norm, syllables, stressAt } from './lyric-words.js?v=3';
import { groove } from './choreo.js?v=10';

const clamp = (v, a, b) => (v < a ? a : v > b ? b : v);
const sm = (u) => { u = clamp(u, 0, 1); return u * u * (3 - 2 * u); };
/** The word timings are the aligner's; measured against six songs the voice itself is heard 30..80 ms before them. Together with the lag
 *  of the pose spring this puts the landing of the hand about 40 ms before the written time: on the sound. */
const LEAD = 0.02;
const BODY_LEAD = 0.05;
/** his clock runs this far ahead of the sound (LEAD and the song's own 0.07 s), because what is eased arrives later. A touch is not eased: it takes this off again */
const AHEAD = LEAD + 0.07;
/** a silence shorter than this belongs to the performance; in a longer one he dances or plays */
const GAP = 3;

export const STYLE = {
  //        meaning gestures at least this far apart, delivery ones, longest stretch without a stroke, travel time, follow the syllables
  rap: { gap: 0.58, flowGap: 0.4, fill: 0.95, travel: 0.43, pulse: 0.17, flow: ['chop', 'jab', 'pat', 'scoop', 'across', 'sideOut', 'twoChop'], hook: ['hype', 'slam', 'crowdPoint', 'bounceHigh', 'fistUp', 'twoChop'], long: ['armsWide', 'pullDown', 'reachHigh'], rest: ['settle', 'settleOpen'], off: ['counter', 'low', 'belt', 'counter'] },
  sing: { gap: 0.85, flowGap: 0.75, fill: 1.9, travel: 0.62, pulse: 0.34, flow: ['offer', 'sideHand', 'reach', 'heartOne', 'offerBoth', 'smooth'], hook: ['armsWide', 'reachHigh', 'offerBoth', 'offer', 'pullDown', 'reach'], long: ['reachHigh', 'armsWide', 'reach', 'pullDown'], rest: ['settleOpen', 'settle'], off: ['low', 'mic', 'chest', 'low'] },
  rock: { gap: 0.7, flowGap: 0.55, fill: 1.4, travel: 0.46, pulse: 0.24, flow: ['slam', 'jab', 'clench', 'offer', 'sideOut', 'twoChop'], hook: ['fistUp', 'horns', 'slam', 'crowdPoint', 'armsWide', 'pullDown'], long: ['pullDown', 'reachHigh', 'armsWide'], rest: ['settle', 'settleOpen'], off: ['counter', 'mic', 'belt', 'low'] },
  country: { gap: 0.8, flowGap: 0.7, fill: 1.8, travel: 0.55, pulse: 0.3, flow: ['offer', 'sideHand', 'jab', 'pat', 'scoop', 'heartOne'], hook: ['offerBoth', 'crowdPoint', 'fistUp', 'armsWide', 'offer'], long: ['reachHigh', 'armsWide', 'pullDown'], rest: ['settleOpen', 'settle'], off: ['belt', 'mic', 'low', 'belt'] },
};
/** the body under the hands, per delivery (choreo.js groove) */
const GROOVE = {
  rap: { knee: 0.03, sway: 0.03, roll: 2.6, twist: 4, nod: 6, tilt: 3, look: 4, chest: 2.6, lean: 3 }, sing: { knee: 0.011, sway: 0.042, roll: 3, twist: 3, nod: 2.6, tilt: 4, look: 5, chest: 1.4, half: true },
  rock: { knee: 0.028, sway: 0.026, roll: 2.2, twist: 3, nod: 8, tilt: 2, look: 3, chest: 3, lean: 2 }, country: { knee: 0.017, sway: 0.04, roll: 3, twist: 3, nod: 4.5, tilt: 3.5, look: 5, chest: 1.8, half: true },
};

function hash(s) { let h = 2166136261; for (let i = 0; i < s.length; i++) { h ^= s.charCodeAt(i); h = Math.imul(h, 16777619); } return h >>> 0; }
/** small seeded generator: the plan must come out the same every time */
function rng(seed) { let a = seed >>> 0; return () => { a = (a + 0x6d2b79f5) | 0; let t = Math.imul(a ^ (a >>> 15), 1 | a); t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t; return ((t ^ (t >>> 14)) >>> 0) / 4294967296; }; }
/** last vowel sound with what follows it: "stone" / "phone" agree */
function rime(w) { const m = w.replace(/[^a-z]/g, '').replace(/([^aeiou])e$/, '$1').match(/[aeiouy]+[^aeiouy]*$/); return m ? m[0] : ''; }
const NEG = 'no';
/** smallest distance between two words that count */
function tightest(L) { let m = 9, p = -9; for (const x of L) if (!x.light) { m = Math.min(m, x.h - p); p = x.h; } return m; }

/** words sung per second inside a line, the middle line of the song */
export function wordRate(track) {
  const r = []; for (const l of track.lines) if (l.words.length > 3) r.push((l.words.length - 1) / Math.max(0.3, l.words[l.words.length - 1].t0 - l.words[0].t0));
  r.sort((a, b) => a - b); return r.length ? r[r.length >> 1] : 2;
}
/** rap | sing | rock | country. `style` = the cue sheet's or the metadata's word for it; unknown = the words' own speed tells */
export function deliveryOf(style, rate) {
  const s = String(style || '');
  if (/hip|rap|trap/.test(s)) return rate < 1.9 ? 'sing' : 'rap'; if (/country/.test(s)) return rate > 3.8 ? 'rap' : 'country'; if (/rock|metal|punk|guitar/.test(s)) return 'rock';
  if (/ballad|jazz|chill|reggae/.test(s)) return rate > 4.2 ? 'rap' : 'sing';
  return rate >= 2.9 ? 'rap' : 'sing';
}

/** what each word of a line is worth: [{ w, c, own, neg, light, h, dur, s }]  h = when its stressed syllable starts */
function readLine(line, offset, C) {
  const list = line.words.map((x) => norm(x.w)), out = [];
  for (let i = 0; i < list.length; i++) { const w = list[i], x = line.words[i], syl = syllables(w), dur = Math.max(0.08, x.t1 - x.t0); out.push({ w, c: conceptOf(w), neg: 0, light: LIGHT.has(w), syl, dur, h: x.t0 - offset + stressAt(w, syl) * Math.min(dur, 0.42), end: x.t1 - offset, s: 0, list: /[,;:.!?]$/.test(x.w) }); }
  for (let i = 0; i < list.length; i++) { const m = idiomAt(list, i); if (!m) continue; for (let j = i; j < i + m.n; j++) out[j].c = ''; const at = m.c === 'back' || m.c === 'raise' || m.c === 'up' || m.c === 'here' ? i + m.n - 1 : i; out[at].c = m.c; out[at].light = false; i += m.n - 1; }
  // "don't stop", "no panic": the next word that counts is under the negation
  for (let i = 0; i < out.length; i++) if (out[i].c === NEG) for (let j = i + 1, n = 0; j < out.length && n < 1 && j < i + 4; j++) if (!out[j].light) { if (out[j].c && out[j].c !== NEG) out[j].neg = 1; n++; }
  const last = out.length - 1, durs = out.map((x) => x.dur).sort((a, b) => a - b), md = durs[durs.length >> 1] || 0.2;
  for (let i = 0; i <= last; i++) {
    const x = out[i]; let s = x.light ? 0 : 0.5; if (i === last && !(x.light && x.dur < 0.3)) s += 0.75;
    if (x.dur > md * 1.6) s += 0.3; if (x.dur > 0.6) s += 0.5; if (x.syl > 2) s += 0.2;
    if (i < last && !x.light && rime(x.w) && rime(x.w) === rime(out[last].w)) s += 0.25;
    if (C && C.beats) { const b = nearBeat(C, x.h); if (b.d < 0.09) s += b.strong ? 0.35 : 0.15; }
    x.s = s;
  }
  return out;
}
const NB = { d: 9, strong: false };
function nearBeat(C, t) { const b = C.beats; let lo = 0, hi = b.length - 1; while (lo < hi) { const m = (lo + hi + 1) >> 1; if (b[m] <= t) lo = m; else hi = m - 1; } const j = lo + 1 < b.length && b[lo + 1] - t < t - b[lo] ? lo + 1 : lo; NB.d = Math.abs(b[j] - t); NB.strong = (((j - C.downbeat) % 2) + 2) % 2 === 0; return NB; }
function energyAt(C, t, dflt) { if (!C || !C.energy) return dflt; return clamp(C.energy[clamp(Math.round(t * (C.energyHz || 2)), 0, C.energy.length - 1)] / 100, 0, 1); }
function kindAt(C, t) { if (C) for (const s of C.sections) if (t >= s.t0 && t < s.t1) return s.kind; return ''; }

/**
 * track: normalizeLyricTrack() result with real timings;  opt: { style, cues (readCues() result or null) }
 * -> { delivery, events, spans, lines }.  event: { h, T, g, m, k, hi, pul:[{t, a, x}], dur, off, st, fw, word, line, why }
 */
export function planSong(track, opt) {
  const C = (opt && opt.cues) || null, off = track.offset || 0;
  // a file in the wrong order must not cost him the song: everything after this counts on rising times
  const byTime = (a, b) => a.t0 - b.t0, raw = track.lines.filter((l) => l.words.length).map((l) => ({ words: l.words.slice().sort(byTime) })).sort((a, b) => a.words[0].t0 - b.words[0].t0);
  const rate = wordRate({ lines: raw }), delivery = deliveryOf((C && C.style) || (opt && opt.style) || '', rate), S = STYLE[delivery];
  const lines = raw.map((l) => readLine(l, off, C)), keys = lines.map((l) => l.map((x) => x.w).join(' ')), times = new Map();
  const best = new Map();      // of a line that comes back, the time that leaves most room between its words decides what fits on it
  for (let i = 0; i < keys.length; i++) { const k = keys[i], len = tightest(lines[i]); times.set(k, (times.get(k) || 0) + 1); if (!best.has(k) || len > best.get(k).len) best.set(k, { len, L: lines[i] }); }
  const R = rng(hash(keys.slice(0, 24).join('|') + keys.length)), used = new Map(), saidAt = new Map(), known = new Map(), events = [], info = [];
  const start = Math.floor(R() * 2); let turnNo = 0, lastFlow = '', lastFirst = null, block = 0, blockHook = null;
  const age = (g) => (used.has(g) ? turnNo - used.get(g) : 99);
  /** the one of these he has not done for longest; a little chance so that two songs do not run through the same order */
  const freshest = (list, not) => { let best = '', bs = -1; for (const g of list) { if (g === not && list.length > 1) continue; const v = Math.min(age(g), 14) + R() * 3; if (v > bs) { bs = v; best = g; } } return best; };
  const take = (g) => { used.set(g, turnNo++); return g; };

  for (let li = 0; li < lines.length; li++) {
    const now = lines[li], key = keys[li], L = best.get(key).L, n = times.get(key), t0 = now[0].h, kind = kindAt(C, t0), hook = kind === 'hook' || (n > 1 && kind !== 'verse');
    const gapBefore = li ? t0 - lines[li - 1][lines[li - 1].length - 1].end : 99; if (hook !== blockHook || gapBefore > 2.5) { block++; blockHook = hook; }
    let tpl = known.get(key);
    if (!tpl && L.some((x) => grave(x.w))) known.set(key, tpl = Object.assign([{ i: 0, g: 'settle', c: '', why: 'quiet', m: 1, hi: 0, kr: 0 }], { n: 0 }));
    if (!tpl) {
      tpl = []; const cand = [], twin = lastFirst && L.length > 2 && !hook && lastFirst.w === L[0].w && lastFirst.li === li - 1 ? lastFirst : null;      // "Every ... / Every ...": the same start again, on the other hand
      for (let i = 0; i < L.length; i++) {
        const x = L[i]; if (!x.c || !CONCEPTS[x.c]) continue; const K = CONCEPTS[x.c]; let w = K.w * (x.light && !/^(me|you|us|all|no)$/.test(x.c) ? 0.55 : 1), c = x.c;
        if (x.neg) { if (K.neg === 'drop') continue; if (HANDS[K.neg]) { cand.push({ i, v: w + 0.3 + x.s, g: K.neg, c }); continue; } w *= 0.75; }
        const ago = saidAt.has(c) ? li - saidAt.get(c) : 99; if (ago < 1) w *= 0.45; else if (ago < 3) w *= /^(me|you|us|all)$/.test(c) ? 0.5 : 0.8;
        if (w + 0.45 * x.s < 0.9) continue;
        cand.push({ i, v: w + 0.45 * x.s, g: '', c });
      }
      cand.sort((a, b) => b.v - a.v || a.i - b.i);
      // "up, down, out": things said one by one may follow each other quicker than the words of a sentence
      const listed = (a, b) => { for (let j = Math.min(a, b); j < Math.max(a, b); j++) if (L[j].list || (L[j].c === NEG && L[Math.max(a, b)].neg)) return true; return false; };
      const far = (i, gap, one) => tpl.every((q) => Math.abs(L[q.i].h - L[i].h) >= (one && listed(q.i, i) ? Math.min(gap, 0.36) : gap));
      for (const q of cand) if (far(q.i, S.gap, true) && !tpl.some((o) => o.c === q.c && !listed(o.i, q.i))) {      // (one picture per idea and line)
        const list = CONCEPTS[q.c].g, g = q.g || (list.length > 1 ? freshest(list, tpl.length ? tpl[tpl.length - 1].g : '') : list[0]);
        tpl.push({ i: q.i, g: take(g), c: q.c, why: q.g ? 'not ' + q.c : q.c }); saidAt.set(q.c, li);
      }
      // the rest of the line: a delivery stroke wherever the hands would hang still, on the most stressed word there
      const pool = hook ? S.hook : S.flow;
      const flowAt = (i) => {
        // after an arm that went up comes one that goes down, and the other way round
        let before = null; for (const q of tpl) if (q.i < i) before = q; const rise = before ? HANDS[before.g].pre[1] : 0, fit = rise < -0.15 ? pool.filter((g) => HANDS[g].pre[1] > 0.05) : rise > 0.12 ? pool.filter((g) => HANDS[g].pre[1] < 0.05) : pool;
        const x = L[i], g = x.dur > 0.85 ? freshest(S.long, lastFlow) : freshest(fit.length ? fit : pool, lastFlow); lastFlow = g; tpl.push({ i, g: take(g), c: '', why: x.dur > 0.85 ? 'held' : 'flow' }); };
      for (let guard = 0; guard < 6; guard++) {
        tpl.sort((a, b) => a.i - b.i); let best = -1, bv = 0;
        for (let i = 0; i < L.length; i++) {
          if (!far(i, S.flowGap)) continue; let a = L[0].h - 0.3, z = L[L.length - 1].h + 0.3; for (const q of tpl) { if (q.i < i) a = L[q.i].h; else { z = L[q.i].h; break; } }
          const room = z - a, v = L[i].s + (tpl.length ? 0 : 0.5) + (L[i].dur > 0.85 ? 1 : 0); if ((room > S.fill || !tpl.length || (i === L.length - 1 && L[i].s > 0.6)) && v > bv) { bv = v; best = i; }
        }
        if (best < 0) break; flowAt(best);
      }
      tpl.sort((a, b) => a.i - b.i);
      // which hand: a side for two lines, then the other; inside a line it may change when there is time for it
      let m = ((li >> 1) + start) % 2 ? 1 : -1; if (twin && tpl.length) { if (twin.c && twin.c === tpl[0].c) tpl[0].g = twin.g; m = -twin.m; }
      for (let q = 0; q < tpl.length; q++) { if (q && !HANDS[tpl[q].g].two && L[tpl[q].i].h - L[tpl[q - 1].i].h > 0.6 && R() < 0.4) m = -m; tpl[q].m = m; tpl[q].hi = tpl[q].c ? 0 : (R() - 0.4) * 0.07; tpl[q].kr = R() * 0.16 - 0.06; }
      // the stressed words in between: small bounces of the hand that is up
      for (let i = 0; i < L.length; i++) { const x = L[i]; if (x.s < 0.45 || tpl.some((q) => q.i === i)) continue; let own = null; for (const q of tpl) if (q.i < i) own = q; if (own) (own.p || (own.p = [])).push(i); }
      known.set(key, tpl); tpl.n = 0;
    }
    if (tpl.length) lastFirst = { w: L[0].w, li, m: tpl[0].m, g: tpl[0].g, c: tpl[0].c };
    const e = energyAt(C, t0, hook ? 0.82 : 0.6), stance = Math.floor(li / 2) % 3, st = (li >> 1) % 2 ? 1 : -1, again = tpl.n++;
    for (const q of tpl) {
      const x = now[q.i]; if (!x) continue; const D = HANDS[q.g], pul = [];
      if (q.p) for (const i of q.p) if (now[i]) pul.push({ t: now[i].h, a: clamp(0.45 + 0.35 * now[i].s, 0.5, 1), x: ((i * 7 + li) % 3 - 1) * 0.022 });
      const k = clamp(0.76 + 0.34 * e + q.kr + (hook ? 0.06 + 0.03 * Math.min(4, again) : 0), 0.7, 1.28);
      events.push({ h: x.h, T: 0, g: q.g, m: q.m, k, hi: q.hi, pul, dur: x.end - x.h > 0.5 ? Math.min(3, x.end - x.h) : 0.55, off: S.off[block % S.off.length], st, fw: q.why === 'quiet' ? 0 : hook ? 1 : stance === 2 ? 0.6 : 0, word: x.w, line: li, why: q.why, end: Math.max(x.end, x.h + (D.hold || 0.35)), e });
    }
    info.push({ key, hook, n, t0, t1: now[now.length - 1].end });
  }
  return { delivery, rate, events: settle(events, info, S), spans: spans(events, info), lines: info };
}

/** times that depend on the neighbours: how long a hand may travel, which bounces still fit, where he lets go between lines */
function settle(ev, info, S) {
  ev.sort((a, b) => a.h - b.h); const out = [];
  for (let i = 0; i < ev.length; i++) {
    const e = ev[i]; let p = out[out.length - 1];
    if (p && e.h - p.h < 0.26) { if (e.why !== 'quiet') continue; out.pop(); p = out[out.length - 1]; }      // the quiet line wins over the last stroke of the one before
    // a delivery stroke squeezed against the next line's first word is only a twitch: leave it out
    if (e.why === 'flow' && ((ev[i + 1] && ev[i + 1].h - e.h < 0.4) || (p && e.h - p.h < 0.4))) continue;
    const nx = ev[i + 1], lineEnd = info[e.line].t1, stop = Math.max(e.end, nx && nx.line === e.line ? e.end : lineEnd);
    let from = p ? p.h + 0.1 : -9; if (p) { p.pul = p.pul.filter((q, j, a) => q.t > p.h + S.pulse && q.t < e.h - 0.36 && (!j || q.t - a[j - 1].t > S.pulse)); if (p.pul.length) from = Math.max(from, p.pul[p.pul.length - 1].t + 0.05); }
    e.T = clamp(e.h - from, 0.16, Math.max(S.travel, (HANDS[e.g].drop || 0.13) + 0.14)); out.push(e);
    // a real pause: the hands come down and wait, they do not freeze in the air
    if (nx && nx.h - stop > 1.15) { const r = S.rest[(e.line + i) % S.rest.length]; out.push({ h: stop + 0.5, T: 0.5, g: r, m: e.m, k: 1, hi: 0, pul: [], dur: 1, off: e.off, st: e.st, fw: 0, word: '', line: e.line, why: 'pause', end: stop + 0.6, e: e.e }); }
  }
  const z = out[out.length - 1]; if (z) z.pul = z.pul.filter((q, j, a) => q.t > z.h + S.pulse && (!j || q.t - a[j - 1].t > S.pulse));
  return out;
}
/** the stretches of the song he performs */
function spans(ev, info) {
  const s = []; let a = null;
  for (const l of info) { if (a && l.t0 - a[1] < GAP) a[1] = l.t1; else { a = [l.t0, l.t1]; s.push(a); } }
  for (const x of s) { x[0] -= 0.75; x[1] += 0.55; } return s;
}

/** height of the wind-up at time t before / after a hit at h: 1 = fully wound up, 0 = landed; hard strokes speed up into the word */
export function stroke(t, h, T, drop, soft) {
  const w = h - drop, a = h - T;
  if (t < a) return 0; if (t < w) return sm((t - a) / Math.max(0.03, w - a));
  if (t < h) { const x = (t - w) / drop; return soft ? 1 - sm(x) : 1 - x * x; }
  const u = t - h; return soft || u > 0.6 ? 0 : -0.2 * Math.exp(-u * 13) * Math.sin(u * 24);
}

/** no arm is quicker than this (m/s): a long way in a short time, or a jump in the song, stays a movement */
const HAND_MAX = 3.5;

/** a finger that circles in the air (hands.js ring): rad/s */
const RING = 2 * Math.PI * 2.2;
const REST = { h: -9, T: 0.4, g: 'settle', m: 1, k: 1, hi: 0, pul: [], dur: 1, off: 'counter', st: 1, fw: 0, word: '', line: -1, why: 'rest', e: 0.5 };
const LIVE = () => ({ ...REST, pul: [{ t: -9, a: 0, x: 0 }, { t: -9, a: 0, x: 0 }], why: 'voice' });

export class Performer {
  constructor() {
    this.plan = null; this.key = null; this.i = 0; this.w = 0; this.gesture = ''; this.word = ''; this.held = '';
    this.a = makePose(); this.b = makePose(); this.fingers = new FingerLayer(); this.zeroHand = [0, 0, 0]; this.last = [0, 0, 0, 0, 0, 0];
    this.touch = { hands: [null, null], pair: null }; this.recs = [0, 1].map(() => ({ s: null, w: 1, d: [0, 0, 0], in: 0.24 })); this.two = { s: null, w: 1, in: 0.24, open: [0, 0], lag: [0, 0], lev: [0, 0], aside: [0, 0], m: 0, up: 0, on: NaN, first: undefined, every: undefined };
    this.lv = { on: 0, env: 0, slow: 0, last: -9, n: 0, cur: LIVE(), prev: LIVE(), score: 0, i: 0, rate: 0 }; this.delivery = 'rap'; this.liveOn = false; this.planMs = 0; this.n = 0; this.wrote = -9; this.own = 1;
  }
  /** (re)plan when the song, its cue sheet or its known style changed. Guessed timings are not used. */
  setSong(track, cues, style) {
    const real = track && track.lines && track.lines.length && track.source !== 'estimated' ? track : null;
    if (this.track === real && this.cues === cues && this.style === style && this.key !== null) return;
    const fresh = this.track !== real; this.track = real; this.cues = cues; this.style = style; this.key = 1;
    const t = typeof performance !== 'undefined' ? performance.now() : 0;
    this.plan = real ? planSong(real, { cues, style }) : null; if (this.plan && !this.plan.events.length) this.plan = null;
    this.planMs = (typeof performance !== 'undefined' ? performance.now() : 0) - t; this.delivery = this.plan ? this.plan.delivery : deliveryOf((cues && cues.style) || style, 3);
    if (fresh) { this.i = 0; this.liveOn = false; this.lv.score = 0; }
  }
  /** test / demo hook: hold one gesture and repeat it ('' = back to the song) */
  hold(name) { this.held = HANDS[name] ? name : ''; return !!this.held; }

  /** 0..1: how much of him belongs to the performance at song time t */
  want(t) {
    if (this.held) return 1; if (!this.plan) return this.liveOn ? 1 : 0;
    for (const s of this.plan.spans) if (t < s[1] + 0.5) return t < s[0] ? 0 : Math.min(sm((t - s[0]) / 0.4), 1 - sm((t - s[1]) / 0.5));
    return 0;
  }
  /** seconds until he has to perform again (0 = now); a recorded dance needs room to play */
  room(t) { if (this.held) return 0; if (!this.plan) return this.liveOn ? 0 : 99; for (const s of this.plan.spans) if (t < s[1]) return Math.max(0, s[0] - t); return 99; }

  /** once per frame, before write(). now: SongContext.now;  voice: { mid, bass, energy } of the live sound (0..1);  sung: the cue sheet's word that this song has a voice */
  step(dt, now, voice) {
    const t = now.sec + LEAD; this.t = t;
    if (!this.plan && !this.held) this._listen(dt, now, voice, t);
    const w = this.want(t); this.n++;      // (the words may arrive in the middle of a line, and the song may jump: he always takes about 0.3 s to come in or go)
    this.w = this.held ? (this.n < 3 ? w : Math.min(w, this.w + 4 * dt)) : this.plan ? this.w + clamp(w - this.w, -4 * dt, 4 * dt) : this.w + (w - this.w) * Math.min(1, dt * 4); if (this.w < 0.003) this.w = 0; return this.w;
  }

  /** no word timings: strokes on the audible voice's own accents. It claims a voice only when the cue sheet hears one and nobody else leads. */
  _listen(dt, now, v, t) {
    const L = this.lv, C = this.cues, sung = !!(C && C.instruments && C.instruments.vocals >= 0.35) && !now.lead && !/^(solo|instrumental|intro|outro|breakdown)$/.test(now.kind || '');
    const x = v ? v.mid : 0; L.env += (x - L.env) * Math.min(1, dt * (x > L.env ? 28 : 10)); L.slow += (L.env - L.slow) * Math.min(1, dt * 1.8);
    const up = L.env > L.slow * 1.18 + 0.02 && x > 0.08; L.score += ((sung && x > 0.08 ? 1 : 0) - L.score) * Math.min(1, dt * 0.9);
    this.liveOn = L.score > (this.liveOn ? 0.35 : 0.65); if (!this.liveOn || !up || L.was) { L.was = up; return; } L.was = up;
    const S = STYLE[this.delivery], since = t - L.cur.h;
    if (since > Math.max(0.6, S.flowGap * 1.5)) {
      const p = L.prev; L.prev = L.cur; L.cur = p; const pool = now.kind === 'hook' ? S.hook : S.flow; L.n++;
      const r = Math.abs(Math.sin(L.n * 12.9898 + now.section * 3.1) * 43758.5453) % 1; let g = pool[Math.floor(r * pool.length)]; if (g === L.prev.g) g = pool[(pool.indexOf(g) + 1) % pool.length];
      p.g = g; p.h = t + 0.16; p.T = 0.3; p.m = L.n % 4 < 2 ? 1 : -1; p.k = 0.75 + 0.45 * now.energy; p.hi = (r - 0.5) * 0.07; p.e = now.energy; p.off = 'counter'; p.st = L.n % 8 < 4 ? 1 : -1; p.pul[0].t = p.pul[1].t = -9;
    } else if (since > 0.3) { const q = L.cur.pul[L.i ^= 1]; if (t - L.cur.pul[L.i ^ 1].t > 0.12) { q.t = t + 0.12; q.a = 0.7; q.x = 0; if (L.cur.pul[0].t > L.cur.pul[1].t) { const s = L.cur.pul[0]; L.cur.pul[0] = L.cur.pul[1]; L.cur.pul[1] = s; } } }
  }

  /** the event the hands are on or travelling to, and the one before it */
  _find(t) {
    if (this.held) { const E = this.he || (this.he = { ...REST, pul: [] }), P = 2.2, n = Math.floor(t / P); E.g = this.held; E.h = n * P + 0.6; E.T = 0.5; E.k = 1; E.dur = 1; E.m = n % 2 ? 1 : -1; E.word = this.held; this.cur = E; this.prev = REST; return; }
    if (!this.plan) { this.cur = this.lv.cur; this.prev = this.lv.prev; return; }
    const ev = this.plan.events; let i = this.i; if (i >= ev.length || ev[i].h - ev[i].T > t) i = 0; while (i + 1 < ev.length && ev[i + 1].h - ev[i + 1].T <= t) i++;
    this.i = i; this.cur = ev[i]; this.prev = i ? ev[i - 1] : REST;
  }

  _pose(o, e, t, d) {
    zero(o); const D = HANDS[e.g], a = e.m > 0 ? 'L_' : 'R_', b = e.m > 0 ? 'R_' : 'L_', u = t - e.h, A = e.k;
    if (!D.two) OFF[e.off](o, b, e.m, d);
    D.f(o, a, b, e.m, A, u, clamp(u / e.dur, 0, 1)); o[a + 'y'] += e.hi; if (D.two) o[b + 'y'] += e.hi;
    if (D.claps) { const op = sm((u - 0.1) / 0.15) * (1 - Math.pow(d, 1.6)); o[a + 'x'] += D.claps * op; o[b + 'x'] += D.claps * op; }
    // how he stands: weight on one leg for two lines, a step towards the people on the hook
    // (over a recorded dance he stands as the dancer does: a stance of his own shoved both shoes along the floor at once, like a puppet set down elsewhere)
    const f = e.st > 0 ? 'R_' : 'L_', s = f === 'L_' ? 1 : -1, w = this.own, st = e.st * w, fw = e.fw * w; o.px += 0.028 * st; o.prz += 1.8 * st; o.s1z -= 1.4 * st; o.s2z -= st; o[f + 'sx'] += 0.03 * s * w; o[f + 'sz'] += 0.05 * w + 0.05 * fw; o[f + 'fy'] += 8 * w; o.pz += 0.022 * fw; o.s1x += 1.5 * fw;
    return o;
  }

  /** the pose at this moment into o. c: Choreo's beat context (b, m, a, w1 ...) */
  write(o, c, dt) {
    const t = this.t; this._find(t); const e = this.cur, p = this.prev, D = HANDS[e.g], d = Math.pow(0.5 + 0.5 * Math.cos(c.b * 2 * Math.PI), 1.4);
    const drop = Math.min(D.drop || 0.13, e.T * 0.55), s = sm((t - e.h + e.T) / Math.max(0.08, e.T - drop * 0.6)), W = stroke(t, e.h, e.T, drop, D.soft) * e.k;
    this.gesture = t > e.h - 0.12 ? e.g : p.g; this.word = t > e.h - 0.12 ? e.word : p.word;
    this.own = 1 - (c.cap || 0); this._pose(this.a, p, t, d); this._pose(this.b, e, t, d); mix(o, this.a, this.b, s); this.fingers.step(dt, this.a, this.b, s, this.n - this.wrote >= 3);
    // bounces on the words after the hit
    let P = 0, px = 0, last = e.h; for (let i = 0; i < e.pul.length; i++) { const q = e.pul[i]; if (q.t <= last) continue; const g = Math.min(0.26, q.t - last), x = (t - q.t + g) / g; if (x > 0 && x < 1) { P = (x < 0.6 ? sm(x / 0.6) : 1 - Math.pow((x - 0.6) / 0.4, 2)) * q.a; px = q.x * sm(x); } else if (x >= 1 && (i + 1 >= e.pul.length || t < e.pul[i + 1].t - 0.26)) px = q.x; last = q.t; }
    const pre = D.pre, pul = D.pul || this.zeroHand, a = e.m > 0 ? 'L_' : 'R_', b = e.m > 0 ? 'R_' : 'L_', q2 = D.preB || pre;
    o[a + 'x'] += pre[0] * W + pul[0] * P + px; o[a + 'y'] += pre[1] * W + pul[1] * P; o[a + 'z'] += pre[2] * W + pul[2] * P;
    if (D.two) { o[b + 'x'] += q2[0] * W + pul[0] * P; o[b + 'y'] += q2[1] * W + pul[1] * P; o[b + 'z'] += q2[2] * W + pul[2] * P; }
    if (D.snaps || HANDS[p.g].snaps) this._snap(o, D.snaps ? e : p, t - AHEAD);
    this._touch(D, e, p, t - AHEAD, drop, c);
    // on the way the hand goes around the chest and the monitor, not through them
    if (s > 0 && s < 1) for (let i = 0; i < 2; i++) { const h = i ? 'R_' : 'L_', far = Math.abs(this.a[h + 'x'] - this.b[h + 'x']) + Math.abs(this.a[h + 'y'] - this.b[h + 'y']), arc = Math.sin(Math.PI * s) * Math.min(1, far * 2.2); o[h + 'z'] += (Math.min(this.a[h + 'z'], this.b[h + 'z']) < 0.25 && Math.min(this.a[h + 'x'], this.b[h + 'x']) < 0 ? 0.15 : 0.05) * arc; if (Math.max(this.a[h + 'y'], this.b[h + 'y']) > 0.05) o[h + 'x'] += 0.09 * arc; }
    const go = this.w > 0.05 && this.n - this.wrote < 3; this.wrote = this.n;      // (when he starts, the blend itself is the movement, and `last` is old)
    for (let i = 0; i < 2; i++) { const h = i ? 'R_' : 'L_'; keepOff(o, h); if (go) limit(o, h, this.last, i * 3, HAND_MAX * dt); this.last[i * 3] = o[h + 'x']; this.last[i * 3 + 1] = o[h + 'y']; this.last[i * 3 + 2] = o[h + 'z']; }
    // the body answers: it gathers before the word and gives on it
    const tb = t + BODY_LEAD, u = tb - e.h; let acc = u < 0 ? -0.45 * sm((u + Math.min(0.3, e.T)) / 0.18) : Math.exp(-u * 6); if (u >= 0) for (let i = 0; i < e.pul.length; i++) { const v = tb - e.pul[i].t; if (v >= 0 && v < 0.6) acc = Math.max(acc, 0.55 * e.pul[i].a * Math.exp(-v * 8)); }
    if (e.why === 'pause' || e.why === 'rest' || e.why === 'quiet') acc = 0; if (D.soft) acc *= 0.35; acc *= e.k;
    o.py -= 0.011 * acc; o.s2x += 2.6 * acc; o.hx += 4.5 * acc; o.nx += 1.5 * acc; o.s1z -= 1.2 * acc * e.m; o[a === 'L_' ? 'shl' : 'shr'] -= 2.5 * acc;
    const G = GROOVE[this.delivery], k = 1 - (c.cap || 0), a0 = c.a;      // where a recorded dance is the body, nothing sways on top of it
    if (k >= 1) groove(o, c, G); else if (k > 0.004) { c.a *= k; groove(o, c, { ...G, lean: (G.lean || 0) * k, look: (G.look || 0) * k }); c.a = a0; }
    return o;
  }
  /** the click of a snap on the word, and again on the words he bounces on */
  _snap(o, e, t) {
    const a = e.m > 0 ? 'L_' : 'R_'; let x = t - e.h, P = 1; for (const q of e.pul) { const y = t - q.t; if (Math.abs(y) < Math.abs(x)) { P = Math.min(1, Math.abs(x - y)); x = y; } else P = Math.min(P, Math.max(0.3, Math.abs(y - x))); }
    snapAt(o, a, x, P);
  }
  /** What the hands have to lie on now, worked out backwards from the word: `t` is the time of the SOUND, and at the word the way that is left is
   *  exactly nothing. The sign he is on keeps its place until the hand has to leave for the next one. */
  _touch(D, e, p, t, drop, c) {
    const T = this.touch, lead = Math.min(Math.max(e.T * 0.95, drop + 0.05, 0.4), Math.max(0.16, e.h - p.h - 0.04)), go = t > e.h - lead, E = go ? e : p, N = go ? D : HANDS[p.g];
    const out = clamp(lead + 0.05, 0.28, 0.45);      // he lets go in time, and the hand has the whole way for it
    for (let i = 0; i < 2; i++) this.recs[i].out = out; this.two.out = out;
    T.hands[0] = T.hands[1] = T.pair = null; if (!N.on && !N.pair) return;
    const away = !go ? 0 : t < e.h - drop ? 1 : Math.max(0, stroke(t, e.h, e.T, drop, N.soft)), pre = N.pre, pul = N.pul || this.zeroHand; let P = 0;
    for (let i = 0; i < E.pul.length; i++) { const q = E.pul[i], g = 0.26, x = (t - q.t + g) / g; if (q.t > E.h + 0.1 && x > 0 && x < 1) P = Math.max(P, (x < 0.6 ? sm(x / 0.6) : 1 - Math.pow((x - 0.6) / 0.4, 2)) * q.a); }
    if (N.pair) {
      const r = T.pair = this.two; r.s = N.pair; r.id = E.h; r.left = E.h - t; r.in = Math.min(0.24, lead * 0.6); r.m = 0; r.lag[0] = r.lag[1] = 0; r.open[0] = r.open[1] = pre[0] * away * E.k; if (N.pair.stack) {      // with music the hands land on the beat; where is settled once for each word
        const x = t - E.h; if (r.on !== E.h) { r.on = E.h; r.every = c.spb > 0 ? c.spb : undefined; r.first = c.spb > 0 ? onBeat(x, c.bt, c.spb) : undefined; }
        stackAt(r, x, E.m > 0 ? 0 : 1, r.first, r.every); return;
      } if (!N.claps) return;
      // the word is the first clap; the others fall on the beats while the sign is held
      const x = t - E.h, i = Math.round(c.bt), y = (c.bt - i) * c.spb, more = x > 0 && t - y > E.h + 0.28, P1 = Math.max(0.5, c.spb), open = Math.min(clapOpen(x, P1, 0.8), more ? clapOpen(y, c.spb, 0.4) : 9), l = more && Math.abs(y) < Math.abs(x) ? clapLag(y, c.spb) : clapLag(x, P1), h = E.m > 0 ? 0 : 1;
      r.m = E.m; r.open[h] = N.claps * open; r.open[1 - h] = N.claps * 0.3 * open; r.lag[h] = l; r.lag[1 - h] = l * 0.35; return;
    }
    for (let i = 0; i < 2; i++) {
      const lead1 = (i === 0) === E.m > 0, s = lead1 ? N.on.a : N.on.b; if (!s) continue; const r = T.hands[i] = this.recs[i], f = lead1 ? pre : N.preB || pre;
      const back = N.way ? N.way(t - E.h) : 0; r.s = s; r.id = E.h; r.left = E.h - t; r.in = Math.min(0.24, lead * 0.6); for (let j = 0; j < 3; j++) r.d[j] = f[j] * (away * E.k + back) + pul[j] * P;
      const x = t - E.h; r.tip = s.tip ? -s.tip * sm((x - 0.05) / 0.35) : 0; if (s.ring) { const k = s.ring * sm((x + 0.15) / 0.3); r.d[1] += k * Math.sin(x * RING); r.d[2] += k * Math.cos(x * RING); }
    }
  }
  /** engine.js: after the body is posed, the real finger shapes. P = the pose that was applied, w = how much of it is the dance */
  applyFingers(body, P, w) { this.fingers.apply(body, P, this.w * w); }
}

function limit(o, h, l, i, d) {
  const x = o[h + 'x'] - l[i], y = o[h + 'y'] - l[i + 1], z = o[h + 'z'] - l[i + 2], r = Math.sqrt(x * x + y * y + z * z); if (r <= d) return;
  const f = d / r; o[h + 'x'] = l[i] + x * f; o[h + 'y'] = l[i + 1] + y * f; o[h + 'z'] = l[i + 2] + z * f;
}
/** last safety: a hand target inside the space of the monitor or the chest is moved out in front of it */
function keepOff(o, h) {
  const x = o[h + 'x'], y = o[h + 'y'], z = o[h + 'z'];
  const px = 0.13 - x, pz = 0.4 - z, py = y - 0.03;      // out by the shortest way: to the side, to the front or down
  if (px > 0 && pz > 0 && py > 0) { if (px <= pz && px <= py) o[h + 'x'] = 0.13; else if (pz <= py) o[h + 'z'] = 0.4; else o[h + 'y'] = 0.03; }
  if (y < 0.02 && x < 0.02 && z < 0.2) o[h + 'z'] = 0.2;
  const r = Math.hypot(o[h + 'x'], o[h + 'y'], o[h + 'z']); if (r > 0.51) { const f = 0.51 / r; o[h + 'x'] *= f; o[h + 'y'] *= f; o[h + 'z'] *= f; }
}
