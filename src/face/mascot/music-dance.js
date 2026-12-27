/**
 * MusicDance — live music-reactive choreography & sing-along lyric-sync for the 3D JamBot character.
 *
 * Loaded only when the "JamBot" face is active (imported by src/face/mascot/engine.js).
 * Reads:
 *   - window.__musicTelemetry (populated each frame by VisualizerModule in app.js when music plays)
 *   - window.musicPlayer (fallback track metadata + audio clock)
 *   - /api/canvas/data/singalong/lyrics-<slug>.json (cached word-level timings from the Sing Along system;
 *     falls back to estimated timings from track metadata lyrics; never calls paid /api/suno endpoints)
 *
 *   - /api/canvas/data/song-cues/cues-<slug>.json (the song's cue sheet: beats, sections, energy, leading instrument)
 *
 * Drives:
 *   - What he does while someone sings or raps: perform.js plans gestures for the words and lands them on their timings.
 *   - What he does to the rest of the music: song-context.js says where in the song we are, choreo.js picks and performs the move (this.pose),
 *     and the recorded full-body dances (dances.js CLIPS, from jambot-dances.glb, see NOTICE-dances.md) are asked from the engine
 *     when the director features one. This file listens: telemetry, style, tempo, lyrics, the singing mouth.
 *   - window.__mascotSingAmp (0..0.92), read by WaveformModule when the AI is NOT speaking so JamBot's
 *     monitor waveform mouth sings cleanly in time with the song's words and immediately yields to speech.
 */

import { SongContext } from './song-context.js?v=2';
import { Choreo, feelOf } from './choreo.js?v=10';
import { Performer } from './perform.js?v=13';
import { CLIPS, dancesFor, tempoOf } from './dances.js?v=2';


const STYLE_PATTERNS = {
  guitar: /\b(guitar|acoustic|rock|country|folk|blues|ballad|indie|metal|punk|grunge|americana|bluegrass|strum|banjo|alt[-\s]?rock|singer[-\s]?songwriter|unplugged)\b/i,
  hiphop: /\b(hip[-\s]?hop|hiphop|rap|trap|boom[-\s]?bap|boombap|phonk|drill|808|bars|spit|spitting|cypher|freestyle|grime|r&b|rnb|g[-\s]?funk|old[-\s]?school)\b/i,
  dance: /\b(pop|edm|electronic|electro|disco|funk|house|techno|synthwave|dance|party|upbeat|reggae|ska|club|hyperpop|dnb|drum\s*and\s*bass|dubstep|trance|bounce)\b/i,
  chill: /\b(lo[-\s]?fi|lofi|jazz|ambient|chill|soul|piano|classical|downtempo|smooth|instrumental|study|relax|mellow|lullaby)\b/i,
};

const SLOW_HINTS = /\b(slow|ballad|acoustic|soft|gentle|tender|mellow|quiet|unplugged|soulful|lullaby|chill|downtempo)\b/i;

/** Exact same slug rule as default-pages/sing-along.html */
export function slugifyTrack(filename) {
  return String(filename || '')
    .replace(/\.[^.]+$/, '')
    .replace(/[^a-zA-Z0-9-_]/g, '_')
    .slice(0, 80);
}

/**
 * Classify song style from metadata + live audio features.
 * Returns { style: 'hiphop'|'guitar'|'dance'|'chill', slow: boolean, source: 'override'|'meta'|'audio'|'default' }.
 */
export function classifyStyle(meta, audio, overrideStyle) {
  const ov = (overrideStyle || '').toLowerCase();
  const bpm = (audio && audio.bpm) || 104;
  const energy = (audio && audio.energy) || 0;
  const subBass = (audio && audio.subBass) || 0;
  const fullBass = (audio && audio.fullBass) || 0;
  const mid = (audio && audio.mid) || 0;
  const lowMid = (audio && audio.lowMid) || 0;

  const text = meta
    ? [meta.genre, meta.style, meta.tags, meta.description, meta.title].filter(Boolean).join(' ')
    : '';
  const metaEnergy = String((meta && meta.energy) || '').toLowerCase();
  const slowFromMeta = SLOW_HINTS.test(text) || metaEnergy === 'low';
  const slow = slowFromMeta || bpm < 94;

  if (ov && ov !== 'auto' && (ov === 'hiphop' || ov === 'guitar' || ov === 'dance' || ov === 'chill')) {
    return { style: ov, slow, source: 'override' };
  }

  // Metadata cues (ignore generic placeholders like "Unknown" or "AI-generated track")
  const cleanText = text.replace(/\b(unknown|ai-generated track)\b/gi, ' ').trim();
  if (cleanText) {
    // Check hiphop vs guitar explicitly; if both appear (e.g. "guitar hip hop"), pick the one named in genre first
    const genreText = String((meta && (meta.genre || meta.style)) || '');
    if (STYLE_PATTERNS.guitar.test(genreText)) return { style: 'guitar', slow, source: 'meta' };
    if (STYLE_PATTERNS.hiphop.test(genreText)) return { style: 'hiphop', slow, source: 'meta' };
    if (STYLE_PATTERNS.dance.test(genreText)) return { style: 'dance', slow, source: 'meta' };
    if (STYLE_PATTERNS.chill.test(genreText)) return { style: 'chill', slow: true, source: 'meta' };

    if (STYLE_PATTERNS.guitar.test(cleanText)) return { style: 'guitar', slow, source: 'meta' };
    if (STYLE_PATTERNS.hiphop.test(cleanText)) return { style: 'hiphop', slow, source: 'meta' };
    if (STYLE_PATTERNS.dance.test(cleanText)) return { style: 'dance', slow, source: 'meta' };
    if (STYLE_PATTERNS.chill.test(cleanText)) return { style: 'chill', slow: true, source: 'meta' };
  }

  // Live audio fallback (for tracks with genre === 'Unknown')
  if (audio && audio.samples > 20) {
    const midSum = mid + lowMid;
    if (bpm < 94 && midSum > fullBass * 1.05 && energy < 0.48) {
      return { style: 'guitar', slow: true, source: 'audio' };
    }
    if (subBass > 0.30 && bpm >= 70 && bpm <= 112 && subBass >= mid * 0.85) {
      return { style: 'hiphop', slow, source: 'audio' };
    }
    if (bpm >= 114 || energy > 0.46) {
      return { style: 'dance', slow: false, source: 'audio' };
    }
    if (energy < 0.28) {
      return { style: 'chill', slow: true, source: 'audio' };
    }
    return { style: 'hiphop', slow, source: 'audio' };
  }

  return { style: metaEnergy === 'low' ? 'chill' : 'dance', slow, source: 'default' };
}

/**
 * Build estimated line/word timings from plain text lyrics (same fallback idea as sing-along.html).
 * Preserves [Verse], [Chorus], [Intro], [Guitar Solo] section markers as metadata instead of sung words.
 */
export function parseEstimatedLyrics(rawLyrics, durationSec) {
  if (!rawLyrics || typeof rawLyrics !== 'string') return null;
  const rawLines = rawLyrics.split(/\r?\n/).map((l) => l.trim()).filter(Boolean);
  if (!rawLines.length) return null;

  const entries = [];
  let section = '';
  for (const line of rawLines) {
    const tag = line.match(/^\[([^\]]+)\]$/);
    if (tag) {
      section = tag[1].toLowerCase();
      continue;
    }
    const clean = line.replace(/\[[^\]]+\]/g, '').trim();
    const words = clean.split(/\s+/).filter(Boolean);
    if (words.length) entries.push({ words, section });
  }
  if (!entries.length) return null;

  const dur = Math.max(20, Number(durationSec) || entries.length * 3.6 + 14);
  const introPad = Math.min(10, Math.max(4, dur * 0.07));
  const outroPad = Math.min(8, Math.max(3, dur * 0.05));
  const span = Math.max(8, dur - introPad - outroPad);
  const totalWords = entries.reduce((s, e) => s + e.words.length, 0) || 1;
  let cursor = introPad;

  const lines = entries.map((e) => {
    const share = (e.words.length / totalWords) * span;
    const lineStart = cursor;
    const lineDur = Math.max(0.8, share * 0.88);
    const step = lineDur / e.words.length;
    const words = e.words.map((w, i) => ({
      w,
      t0: lineStart + i * step,
      t1: lineStart + (i + 0.85) * step,
    }));
    cursor += share;
    return {
      t0: words[0].t0,
      t1: words[words.length - 1].t1,
      section: e.section,
      words,
    };
  });

  return { source: 'estimated', offset: 0, lines };
}

/**
 * Normalize cached sing-along JSON (lines[].words[] with {w, t0, t1}) into flat indexed lookup.
 */
export function normalizeLyricTrack(data) {
  if (!data || !Array.isArray(data.lines) || !data.lines.length) return null;
  const offset = Number(data.offset) || 0;
  const lines = [];
  let section = '';
  for (const raw of data.lines) {
    const rawWords = Array.isArray(raw.words) ? raw.words : [];
    const words = [];
    for (const rw of rawWords) {
      const txt = String(rw.w ?? rw.word ?? '').trim();
      const t0 = Number(rw.t0 ?? rw.start);
      const t1 = Number(rw.t1 ?? rw.end);
      if (!txt || !isFinite(t0)) continue;
      // Detect inline section tags like "[Chorus]" or "[Guitar" "Solo]"
      if (/^\[.*\]$/.test(txt)) {
        section = txt.slice(1, -1).toLowerCase();
        continue;
      }
      words.push({ w: txt, t0, t1: isFinite(t1) && t1 > t0 ? t1 : t0 + 0.25 });
    }
    if (!words.length) continue;
    const lt0 = isFinite(Number(raw.t0)) ? Number(raw.t0) : words[0].t0;
    const lt1 = isFinite(Number(raw.t1)) ? Number(raw.t1) : words[words.length - 1].t1;
    lines.push({
      t0: lt0,
      t1: lt1,
      section: (raw.section || section || '').toLowerCase(),
      text: words.map((x) => x.w).join(' '),
      words,
    });
  }
  if (!lines.length) return null;
  return {
    source: data.source || 'cache',
    offset,
    firstT0: lines[0].t0,
    lastT1: lines[lines.length - 1].t1,
    lines,
  };
}

/**
 * Sample lyric timing state at audio time `sec`.
 * Returns { phase, wordActive, word, wordProgress, wordId, lineText, section, singAmp }.
 */
export function sampleLyricState(track, sec, duration) {
  const t = Number(sec) || 0;
  if (!track || !track.lines || !track.lines.length) {
    // No lyric timings available: treat opening seconds as intro groove, then musical performance
    const introEnd = Math.min(8, Math.max(4, (Number(duration) || 120) * 0.06));
    const phase = t < introEnd ? 'intro' : (duration > 15 && t > duration - 5 ? 'outro' : 'instrumental');
    return { phase, wordActive: false, word: '', wordProgress: 0, wordId: -1, lineText: '', section: '', singAmp: 0 };
  }

  const adj = t + (track.offset || 0);
  if (adj < track.firstT0 - 0.18) {
    return { phase: 'intro', wordActive: false, word: '', wordProgress: 0, wordId: -1, lineText: '', section: 'intro', singAmp: 0 };
  }
  if (adj > track.lastT1 + 1.4) {
    return { phase: 'outro', wordActive: false, word: '', wordProgress: 0, wordId: -1, lineText: '', section: 'outro', singAmp: 0 };
  }

  // Locate active line or gap between lines
  const lines = track.lines;
  for (let li = 0; li < lines.length; li++) {
    const line = lines[li];
    if (adj >= line.t0 - 0.12 && adj <= line.t1 + 0.18) {
      const words = line.words;
      for (let wi = 0; wi < words.length; wi++) {
        const w = words[wi];
        const dur = Math.max(0.08, w.t1 - w.t0);
        if (adj >= w.t0 - 0.03 && adj <= w.t1 + 0.06) {
          const p = Math.min(1, Math.max(0, (adj - w.t0) / dur));
          // Estimate syllables by vowel clusters (1..4) for natural mouth bounces
          const syllables = Math.max(1, Math.min(4, (w.w.toLowerCase().match(/[aeiouy]+/g) || ['a']).length));
          const env = Math.sin(p * Math.PI); // 0 -> 1 -> 0 envelope
          const syl = 0.55 + 0.45 * Math.abs(Math.sin(p * Math.PI * syllables));
          const singAmp = Math.min(0.92, 0.24 + 0.68 * env * syl);
          return {
            phase: 'singing',
            wordActive: true,
            word: w.w,
            wordProgress: p,
            wordId: li * 1000 + wi,
            lineText: line.text,
            section: line.section || '',
            singAmp,
          };
        }
      }
      // Short breath between words inside an active line
      return {
        phase: 'singing',
        wordActive: false,
        word: '',
        wordProgress: 0,
        wordId: li * 1000 + 999,
        lineText: line.text,
        section: line.section || '',
        singAmp: 0.12,
      };
    }
    if (adj < line.t0 - 0.12) {
      const prevEnd = li > 0 ? lines[li - 1].t1 : 0;
      const gap = line.t0 - prevEnd;
      const phase = gap >= 2.2 ? 'instrumental' : 'singing';
      return {
        phase,
        wordActive: false,
        word: '',
        wordProgress: 0,
        wordId: -1,
        lineText: '',
        section: line.section || '',
        singAmp: 0,
      };
    }
  }

  return { phase: 'instrumental', wordActive: false, word: '', wordProgress: 0, wordId: -1, lineText: '', section: '', singAmp: 0 };
}

const VOICE = { mid: 0 };
function clamp(v, lo, hi) { return v < lo ? lo : (v > hi ? hi : v); }

/**
 * Main controller owned by engine.js mount().
 */
/** measured on a rapped verse: the hands land on their words as well as standing still, and the hips still travel 14 to 24 cm */
const CALM = 0.75;
/** the clock of the song runs this much ahead for the body (s): a movement takes that long to arrive. What has to be ON the beat (a clap, a snap) takes it off again */
const AHEAD = 0.07;

export class MusicDance {
  constructor() {
    this.overrideStyle = 'auto';
    this.active = false;
    this.danceW = 0;           // smooth 0..1 blend weight (ramps to 0 during voice turns)
    this.style = 'dance';
    this.styleSource = 'default';
    this.slow = false;
    this.phase = 'idle';
    this.bpm = 104;
    this.beatPhase = 0;        // continuous beats (fractional)
    this.lastBeatCount = -1;
    this.beatPulse = 0;        // sharp 1->0 impulse per beat
    this.wordPulse = 0;        // sharp 1->0 impulse per word onset
    this.lastWordId = -1;
    this.singAmp = 0; this.midHi = 0; this.midLo = 0; this.singer = false;
    this.currentWord = '';
    this.currentLine = '';
    this.lyricSource = 'none';
    this.trackKey = '';
    this.lyricCache = new Map();
    this.lyricTrack = null;
    this.audioAvg = { subBass: 0, fullBass: 0, lowMid: 0, mid: 0, highMid: 0, energy: 0, bpm: 104, samples: 0 };
    this.pendingAudioStyle = '';
    this.pendingStyleTime = 0;
    this.lastTrackTime = 0;
    this.time = 0;
    this.capture = '';         // captured dance clip the layer currently asks for ('' = none)
    this.captureRate = 1;
    this.refusedAt = {};
    this.song = new SongContext();
    this.choreo = new Choreo();
    this.performer = this.choreo.perf = new Performer();   // who sings: gestures on the words
    this.pose = null;          // the eased Pose of this frame (engine.js puts it on the body)
  }

  setStyleOverride(style) {
    const s = String(style || 'auto').toLowerCase();
    if (s === 'auto' || s === 'hiphop' || s === 'guitar' || s === 'dance' || s === 'chill') {
      this.overrideStyle = s;
      return true;
    }
    return false;
  }

  /** [DANCE_STOP]: no dancing to the music until the next song (another track, or the music stopped and started again) */
  hold() { this.held = {}; }
  release() { this.held = null; }
  _stillHeld(tel) {
    if (!this.held) return false;
    const track = tel && tel.active ? tel.track || '' : null;
    if (track === null || (this.held.track !== undefined && track !== this.held.track)) this.held = null;
    else this.held.track = track;
    return !!this.held;
  }

  /** Fetch cached sing-along timings (zero paid Suno calls). */
  _loadLyrics(filename, meta) {
    const key = String(filename || (meta && meta.title) || '');
    if (key === this.trackKey) return;
    this.trackKey = key;
    this.lyricTrack = null;
    this.lyricSource = 'none';
    this.lastWordId = -1;
    this.audioAvg = { subBass: 0, fullBass: 0, lowMid: 0, mid: 0, highMid: 0, energy: 0, bpm: 104, samples: 0 };
    this.pendingAudioStyle = '';
    this.pendingStyleTime = 0;
    this.song.reset();
    this._loadCues(filename);

    if (!key) return;
    if (this.lyricCache.has(key)) {
      const cached = this.lyricCache.get(key);
      this.lyricTrack = cached;
      this.lyricSource = cached ? cached.source : 'none';
      return;
    }

    // Immediate fallback from metadata lyrics if present while async cache lookup resolves
    if (meta && meta.lyrics) {
      const est = normalizeLyricTrack(parseEstimatedLyrics(meta.lyrics, meta.duration_seconds));
      if (est) { this.lyricTrack = est; this.lyricSource = 'estimated'; }
    }

    const s1 = slugifyTrack(filename);
    const s2 = s1.toLowerCase();
    const candidates = s1 ? (s2 !== s1 ? [s1, s2] : [s1]) : [];
    if (!candidates.length || typeof fetch !== 'function') return;

    const myKey = key;
    (async () => {
      for (const sl of candidates) {
        try {
          const res = await fetch(`/api/canvas/data/singalong/lyrics-${encodeURIComponent(sl)}.json`, { cache: 'no-cache' });
          if (!res.ok) continue;
          const raw = await res.json();
          const norm = normalizeLyricTrack(raw);
          if (norm) {
            this.lyricCache.set(myKey, norm);
            if (this.trackKey === myKey) {
              this.lyricTrack = norm;
              this.lyricSource = norm.source || 'cache';
            }
            return;
          }
        } catch (_) { /* ignore missing cache */ }
      }
      if (!this.lyricCache.has(myKey)) this.lyricCache.set(myKey, this.lyricTrack);
    })();
  }

  /** The song's cue sheet, when there is one (404 = none: the live sound and the lyrics carry on alone). */
  _loadCues(filename) {
    const slug = slugifyTrack(filename), key = this.trackKey;
    if (!slug || typeof fetch !== 'function') return;
    (async () => {
      for (const s of slug.toLowerCase() === slug ? [slug] : [slug, slug.toLowerCase()]) {
        try {
          const r = await fetch(`/api/canvas/data/song-cues/cues-${encodeURIComponent(s)}.json`, { cache: 'no-cache' });
          if (!r.ok) continue;
          const j = await r.json();
          if (this.trackKey === key && this.song.setCues(j)) return;
        } catch (_) { /* no cue sheet */ }
      }
    })();
  }

  /** Read live music telemetry (prefers VisualizerModule's FFT telemetry; falls back to window.musicPlayer). */
  _readTelemetry() {
    const tel = typeof window !== 'undefined' ? window.__musicTelemetry : null;
    const mp = typeof window !== 'undefined' ? window.musicPlayer : null;
    const playing = !!((tel && tel.active) || (mp && mp.isPlaying));
    if (!playing) return null;

    const track = (tel && tel.track) || (mp && mp.currentTrack) || '';
    const meta = (tel && tel.meta) || (mp && mp.currentMetadata) || null;
    const audioEl = mp && mp.audio;
    const currentTime = (tel && tel.active && isFinite(tel.currentTime))
      ? tel.currentTime
      : (audioEl && isFinite(audioEl.currentTime) ? audioEl.currentTime : 0);
    const duration = (tel && tel.active && tel.duration > 0)
      ? tel.duration
      : ((audioEl && isFinite(audioEl.duration) && audioEl.duration > 0)
        ? audioEl.duration
        : ((meta && Number(meta.duration_seconds)) || 0));

    return {
      active: true,
      track,
      meta,
      currentTime,
      duration,
      bass: (tel && tel.active ? tel.bass : 0) || 0,
      subBass: (tel && tel.active ? tel.subBass : 0) || 0,
      lowMid: (tel && tel.active ? tel.lowMid : 0) || 0,
      mid: (tel && tel.active ? tel.mid : 0) || 0,
      highMid: (tel && tel.active ? tel.highMid : 0) || 0,
      treble: (tel && tel.active ? tel.treble : 0) || 0,
      fullBass: (tel && tel.active ? tel.fullBass : 0) || 0,
      energy: (tel && tel.active ? tel.energy : 0.35),
      isBeat: !!(tel && tel.active && tel.isBeat),
      beatCount: (tel && tel.active ? tel.beatCount : 0) || 0,
      bpm: (tel && tel.active && tel.bpm > 50 ? tel.bpm : 104),
    };
  }

  /**
   * Advance choreography state once per animation frame (called from engine.js).
   * `voiceBusy` is true while listening / thinking / speaking so JamBot always yields cleanly to voice turns.
   */
  step(dt, voiceBusy, rig) {
    this.time += dt;
    const tel = this._readTelemetry();
    const held = this._stillHeld(tel);
    const wantActive = !!(tel && tel.active && !voiceBusy && !held);
    this.active = wantActive;

    // Smooth blend weight in/out so transitions to/from speech or stop are never jerky
    const targetW = wantActive ? 1 : 0;
    const rate = wantActive ? 5.5 : 8.5;
    this.danceW += Math.max(-4 * dt, (targetW - this.danceW) * Math.min(1, dt * rate));      // raised arms come down, they do not drop in one frame
    if (this.danceW < 0.004 && !wantActive) this.danceW = 0;

    if (!tel || !tel.active) {
      this._driveCapture(rig, false);
      this.phase = 'idle';
      this.singAmp = 0;
      this.currentWord = '';
      this.currentLine = '';
      this._publishMouth(0);
      return;
    }

    // Track change -> load sing-along lyrics
    if ((tel.track || '') !== this.trackKey) {      // (no name = an unknown song: nothing of the previous one may stay)
      this._loadLyrics(tel.track || '', tel.meta);
    }

    // Smooth audio feature averages for unknown-genre classification
    const a = this.audioAvg;
    if (a.samples === 0) { a.energy = tel.energy; a.bpm = clamp(tel.bpm || 104, 65, 175); }   // start from the first reading, not from zero
    const k = Math.min(1, dt * 1.4);
    a.samples++;
    a.subBass += (tel.subBass - a.subBass) * k;
    a.fullBass += (tel.fullBass - a.fullBass) * k;
    a.lowMid += (tel.lowMid - a.lowMid) * k;
    a.mid += (tel.mid - a.mid) * k;
    a.highMid += (tel.highMid - a.highMid) * k;
    a.energy += (tel.energy - a.energy) * k;
    a.bpm += (clamp(tel.bpm || 104, 65, 175) - a.bpm) * Math.min(1, dt * 1.8);
    this.bpm = a.bpm;

    // Classify style (with hysteresis on pure-audio auto inference so style never flickers)
    const cls = classifyStyle(tel.meta, a, this.overrideStyle);
    if (cls.source === 'override' || cls.source === 'meta' || a.samples < 25) {
      this.style = cls.style;
      this.styleSource = cls.source;
      this.slow = cls.slow;
      this.pendingAudioStyle = '';
    } else if (cls.style !== this.style) {
      if (this.pendingAudioStyle === cls.style) {
        this.pendingStyleTime += dt;
        if (this.pendingStyleTime >= 3.2) {
          this.style = cls.style;
          this.styleSource = cls.source;
          this.slow = cls.slow;
          this.pendingAudioStyle = '';
          this.pendingStyleTime = 0;
        }
      } else {
        this.pendingAudioStyle = cls.style;
        this.pendingStyleTime = 0;
      }
    } else {
      this.slow = cls.slow;
      this.pendingAudioStyle = '';
    }

    // Phase-locked beat clock nudged gently toward real detected beats
    const bps = this.bpm / 60;
    this.beatPhase += dt * bps;
    const beatHit = tel.isBeat && tel.beatCount !== this.lastBeatCount;
    if (beatHit) {
      this.lastBeatCount = tel.beatCount;
      this.beatPulse = Math.max(this.beatPulse, clamp(0.55 + tel.fullBass * 0.6, 0.55, 1));
      // Soft phase nudge toward nearest integer beat
      const frac = this.beatPhase - Math.round(this.beatPhase);
      this.beatPhase -= frac * 0.35;
    } else {
      this.beatPulse = Math.max(0, this.beatPulse - dt * 4.5);
    }

    // Sample sing-along lyrics & word timings
    const lyr = sampleLyricState(this.lyricTrack, tel.currentTime, tel.duration);
    this.phase = lyr.phase;
    this.currentWord = lyr.word;
    this.currentLine = lyr.lineText;

    if (lyr.wordActive && lyr.wordId !== this.lastWordId) {
      this.lastWordId = lyr.wordId;
      this.wordPulse = 1;
    } else {
      this.wordPulse = Math.max(0, this.wordPulse - dt * 5.2);
    }

    // Singing waveform mouth amplitude (yields immediately when voiceBusy)
    if (voiceBusy) {
      this.singAmp = 0;
      this._publishMouth(0);
    } else {
      let targetSing = lyr.singAmp;
      // When no lyric timings exist at all on a vocal-mid guitar/chill track after intro, give a gentle subtle hum only on high mid peaks
      if (this.lyricSource === 'none' && !this.song.cues && this.phase !== 'intro' && this.style === 'guitar' && tel.mid > 0.38) {
        targetSing = clamp((tel.mid - 0.32) * 0.85, 0, 0.42);
      }
      // a song with a singer but without word times: the mouth follows the rise and fall of the voice's range, closed in solos
      const own = this.song.cues && this.song.cues.instruments; this.singer = this.lyricSource === 'none' && !!own && own.vocals > 0.4;
      const m = Number(tel.mid) || 0; this.midHi = Math.max(m, this.midHi + (m - this.midHi) * Math.min(1, dt * 0.9)); this.midLo = Math.min(m, this.midLo + (m - this.midLo) * Math.min(1, dt * 0.9));
      if (this.singer) { const x = this.midHi - this.midLo > 0.03 ? (m - this.midLo) / (this.midHi - this.midLo) : 0; const nw = this.song.now, noVoice = nw.lead || (nw.section >= 0 && /^(solo|instrumental|breakdown)$/.test(nw.kind)); targetSing = this.phase !== 'instrumental' || noVoice || m < 0.08 ? 0 : x > 0.3 ? 0.2 + 0.7 * x : 0.1; }
      this.singAmp += (targetSing - this.singAmp) * Math.min(1, dt * 16);
      this._publishMouth(this.singAmp > 0.03 ? this.singAmp : 0);
    }

    // where are we in the song -> what does he do
    const cues = this.song.cues, N = this.song.step(dt, tel, lyr, { beat: this.beatPhase, bpm: this.bpm, energy: this.audioAvg.energy }, AHEAD);
    if (N.exact) this.bpm = N.tempo;
    const feel = this.overrideStyle !== 'auto' ? feelOf(this.style, '', this.slow) : feelOf(this.style, this.styleSource === 'override' ? '' : cues && cues.style, this.slow);
    const can = (n) => !!rig && typeof rig.setCapture === 'function' && rig.has(n) && rig.fits(n) && wantActive && this.time - (this.refusedAt[n] === undefined ? -99 : this.refusedAt[n]) > 5;
    // the words' performer. Its style is only what is known about the song (sheet, metadata, a choice by hand), never the live guess: the plan must not change while he performs
    const known = this.overrideStyle !== 'auto' ? this.overrideStyle : (cues && cues.style) || (this.styleSource === 'meta' ? this.style : '');
    const perf = this.performer; perf.setSong(this.lyricTrack, cues, known); VOICE.mid = tel.mid; perf.step(dt, N, VOICE);
    this.pose = this.choreo.step(dt, N, { perf, feel, ahead: N.exact ? AHEAD : 0, slow: this.slow, soft: this.slow || feel === 'ballad' || feel === 'chill', word: this.wordPulse, amp: this.singAmp, canCapture: can,
      dances: (under) => dancesFor(feel, N.energy, this.bpm, this.style, under), capBeats: (n) => CLIPS[n] ? CLIPS[n].beats / tempoOf(n, this.bpm, this.style).fold : 16, capW: rig && rig.cap ? rig.cap.e : 0 });
    this.feel = feel;
    this._driveCapture(rig, wantActive, N);
    // let go as slowly as the dance itself fades, or the bend it holds back would come out in one frame
    const calm = this.capture ? CALM * this.choreo.pw : 0, was = this._calm || 0; this._calm = was + clamp(calm - was, -dt * 1.3, dt * 1.3);
  }

  /** while the hands perform the words over a recorded dance: how much the trunk holds still */
  get calm() { return this._calm || 0; }

  /** what his hands have to touch at this moment (contact.js), or null */
  get touch() { return this.choreo.touch; }

  /** Ask the rig for the recorded dance the director features, or release the layer. */
  _driveCapture(rig, on, N) {
    const want = on ? this.choreo.capture : '';
    if (!rig || typeof rig.setCapture !== 'function') { this.capture = ''; return; }
    const { rate, fold } = want ? tempoOf(want, this.bpm, this.style) : { rate: 1, fold: 1 };
    this.capture = rig.setCapture(want, rate, CLIPS[want] ? { pos: (N.beat - N.down) * fold, bpm: CLIPS[want].bpm } : null) ? want : '';
    if (want && !this.capture) this.refusedAt[want] = this.time;      // the clip cannot play now: the director picks a move of his own
    this.captureRate = rate;
  }

  _publishMouth(val) {
    if (typeof window !== 'undefined') window.__mascotSingAmp = val;
  }

  state() {
    return {
      active: this.active,
      weight: +this.danceW.toFixed(2),
      style: this.style,
      styleSource: this.styleSource,
      overrideStyle: this.overrideStyle,
      slow: this.slow,
      phase: this.phase,
      bpm: Math.round(this.bpm),
      singAmp: +this.singAmp.toFixed(2),
      lyricSource: this.lyricSource,
      word: this.currentWord,
      line: this.currentLine,
      track: this.trackKey,
      move: this.choreo.move, feel: this.feel || '', section: this.song.now.kind, lead: this.song.now.lead, build: +this.song.now.build.toFixed(2), energy: +this.song.now.energy.toFixed(2),
      beat: +this.song.now.beat.toFixed(2), cues: !!this.song.cues,
      capture: this.capture, gesture: this.choreo.pw > 0.5 ? this.performer.gesture : '', gestureWord: this.choreo.pw > 0.5 ? this.performer.word : '', delivery: this.performer.delivery, planned: this.performer.plan ? this.performer.plan.events.length : 0,
      captureRate: +this.captureRate.toFixed(2),
    };
  }
}
