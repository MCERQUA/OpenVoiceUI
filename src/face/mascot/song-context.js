/**
 * SongContext: what a listener knows about the song at this moment, so the character can react to it.
 *
 * Best source first: the song's cue sheet (/api/canvas/data/song-cues/cues-<slug>.json: tracked beats, sections, energy, which
 * instrument leads; made offline by tools/song-cues), then the word-timed lyrics with their [Hook] / [Guitar Solo] markers, then
 * the live sound. Whatever is missing is left unknown; nothing is guessed and presented as known.
 */
const clamp = (v, a, b) => (v < a ? a : v > b ? b : v);
const KINDS = new Set(['intro', 'verse', 'build', 'hook', 'bridge', 'solo', 'instrumental', 'breakdown', 'outro']);
const INSTR = new Set(['guitar', 'drums', 'piano', 'horns', 'synth', 'bass']);
const num = (x) => typeof x === 'number' && isFinite(x);

/** section marker text ("[Guitar Solo]", "hook - chant, gang vocals") -> kind */
export function sectionKind(text) {
  const t = String(text || '').toLowerCase();
  if (!t) return '';
  if (/solo|riff/.test(t)) return 'solo';
  if (/pre[-\s]?chorus|build|rise|riser/.test(t)) return 'build';
  if (/hook|chorus|drop|refrain|payoff|final/.test(t)) return 'hook';
  if (/break/.test(t)) return 'breakdown';
  if (/bridge/.test(t)) return 'bridge';
  if (/instrumental|interlude/.test(t)) return 'instrumental';
  if (/intro|opening/.test(t)) return 'intro';
  if (/outro|ending|fade/.test(t)) return 'outro';
  if (/verse|rap/.test(t)) return 'verse';
  return '';
}
export function leadFrom(text) {
  const t = String(text || '').toLowerCase();
  if (/guitar|riff|shred/.test(t)) return 'guitar';
  if (/drum/.test(t)) return 'drums';
  if (/piano|keys|organ/.test(t)) return 'piano';
  if (/horn|sax|trumpet|brass/.test(t)) return 'horns';
  if (/bass/.test(t)) return 'bass';
  return '';
}

/** A cue sheet as read from disk -> a safe one, or null when it is not one. Bad rows are dropped, never repaired. */
export function readCues(raw) {
  if (!raw || typeof raw !== 'object' || raw.v !== 1) return null;
  const beats = Array.isArray(raw.beats) ? raw.beats.filter(num) : [];
  for (let i = 1; i < beats.length; i++) if (beats[i] <= beats[i - 1]) { beats.length = i; break; }
  const span = (a) => a && num(a.t0) && num(a.t1) && a.t1 > a.t0;
  const out = {
    beats: beats.length >= 8 ? beats : null,
    bpm: num(raw.bpm) && raw.bpm > 40 && raw.bpm < 240 ? raw.bpm : 0,
    downbeat: Number.isInteger(raw.downbeat) ? ((raw.downbeat % 4) + 4) % 4 : 0,
    duration: num(raw.duration) ? raw.duration : 0,
    style: typeof raw.style === 'string' ? raw.style : '',
    instruments: raw.instruments && typeof raw.instruments === 'object' ? raw.instruments : {},
    energy: Array.isArray(raw.energy) && raw.energy.length > 4 && raw.energy.every(num) ? raw.energy : null,
    energyHz: raw.sources && String(raw.sources.energy_hz) === '1' ? 1 : 2,      // a long song's curve is kept at one value per second
    sections: (Array.isArray(raw.sections) ? raw.sections : []).filter((s) => span(s) && KINDS.has(s.kind)).sort((a, b) => a.t0 - b.t0),
    leads: (Array.isArray(raw.leads) ? raw.leads : []).filter((s) => span(s) && INSTR.has(s.inst)).sort((a, b) => a.t0 - b.t0),
    hits: (Array.isArray(raw.hits) ? raw.hits : []).filter(num),
  };
  return out.beats || out.energy || out.sections.length ? out : null;
}

export class SongContext {
  constructor() { this.reset(); }
  reset() {
    this.cues = null; this.sheet = null; this.bi = 0; this.clock = 0; this.seen = -1;
    this.now = { beat: 0, tempo: 104, exact: false, energy: 0.4, kind: '', next: '', toNext: Infinity, build: 0, lead: '', hit: 0, sing: false, left: Infinity, sec: 0, section: -1, down: 0 };
  }
  setCues(raw) { this.sheet = this.cues = readCues(raw); this.bi = 0; return !!this.cues; }
  /** a sheet of another length belongs to another recording under the same name: not used while the lengths disagree */
  _fit(duration) { const s = this.sheet, d = s && s.duration; this.cues = !s || (d > 0 && duration > 0 && isFinite(duration) && Math.abs(d - duration) > Math.max(2.5, d * 0.02)) ? null : s; }

  /** song position in beats, from the tracked beats (exact whatever the live detector hears) */
  beatAt(t) {
    const b = this.cues && this.cues.beats; if (!b) return null;
    const n = b.length; let i = this.bi; if (i >= n || b[i] > t) i = 0; while (i + 1 < n && b[i + 1] <= t) i++; this.bi = i;
    if (t < b[0]) { const d = b[1] - b[0]; this.tempo = 60 / d; return (t - b[0]) / d; }
    const d = i + 1 < n ? b[i + 1] - b[i] : b[n - 1] - b[n - 2]; this.tempo = 60 / d;
    return i + (t - b[i]) / d;
  }

  /**
   * tel: the live music telemetry; lyr: sampleLyricState(); live: { beat, bpm, energy, style } from the live detector.
   * `lead` seconds are added to the song clock so a movement arrives on the beat and not after it.
   */
  step(dt, tel, lyr, live, lead) {
    this._fit(tel && tel.duration);
    const N = this.now, C = this.cues;
    // audio.currentTime moves in jumps on some browsers: run our own clock and pull it to the song
    if (this.seen < 0 || Math.abs(tel.currentTime - this.clock) > 0.25) this.clock = tel.currentTime;
    else { this.clock += dt; this.clock += (tel.currentTime - this.clock) * Math.min(1, dt * 4); }
    const opening = this.seen < 0; this.seen = tel.currentTime;
    const t = this.clock + (lead || 0); N.sec = t;
    const eb = this.beatAt(t);
    N.exact = eb !== null; N.beat = N.exact ? eb : live.beat; N.tempo = N.exact ? clamp(this.tempo, 40, 220) : live.bpm; N.down = C && N.exact ? C.downbeat : 0;
    N.sing = !!(lyr && lyr.phase === 'singing');
    const dur = tel.duration || (C && C.duration) || 0; N.left = dur > 0 ? dur - t : Infinity;

    let e = clamp((live.energy - 0.12) / 0.5, 0, 1);
    if (C && C.energy) { const x = clamp(t * C.energyHz, 0, C.energy.length - 1.001), i = Math.floor(x), f = x - i; e = clamp((C.energy[i] * (1 - f) + C.energy[i + 1] * f) / 100, 0, 1); }
    N.energy = opening ? e : N.energy + (e - N.energy) * Math.min(1, dt * 3);      // (a quiet song starts quiet, not at the middle)

    let kind = '', next = '', toNext = Infinity, idx = -1, lead2 = '';
    if (C && C.sections.length) {
      const S = C.sections;
      for (let i = 0; i < S.length; i++) if (t >= S[i].t0 && t < S[i].t1) { kind = S[i].kind; idx = i; break; }
      for (let i = 0; i < S.length; i++) if (S[i].t0 > t) { next = S[i].kind; toNext = S[i].t0 - t; break; }
    }
    if (!kind && lyr) {
      kind = sectionKind(lyr.section); lead2 = leadFrom(lyr.section);
      if (lyr.phase === 'intro' || lyr.phase === 'outro') kind = lyr.phase;
      else if (lyr.phase === 'instrumental') kind = kind === 'solo' ? 'solo' : 'instrumental';
      else if (!kind) kind = 'verse';
    }
    if (N.left < 5 && N.left > -1) kind = 'outro';
    N.kind = kind || 'verse'; N.next = next; N.toNext = toNext; N.section = idx;

    let inst = '';
    if (C) for (const L of C.leads) if (t >= L.t0 - 0.2 && t < L.t1) { inst = L.inst; break; }
    if (!inst && !N.sing) inst = lead2;
    N.lead = inst;

    // tension: rises through an intro or a build and in the last bars before a hook
    let b = 0;
    if ((N.kind === 'intro' || N.kind === 'build') && toNext < Infinity && idx >= 0) { const s = C.sections[idx]; b = clamp((t - s.t0) / Math.max(1, s.t1 - s.t0), 0, 1); }
    else if (N.kind === 'intro') b = clamp(t / 12, 0, 1) * 0.6 + N.energy * 0.4;
    if (next === 'hook' && toNext < 4) b = Math.max(b, 1 - toNext / 4);
    N.build += (b - N.build) * Math.min(1, dt * 4);

    let h = 0; if (C) for (const x of C.hits) { const d = t - x; if (d >= 0 && d < 0.4) h = Math.max(h, 1 - d / 0.4); }
    N.hit = h;
    return N;
  }
}
