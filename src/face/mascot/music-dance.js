/**
 * MusicDance — live music-reactive choreography & sing-along lyric-sync for the 3D JamBot character.
 *
 * Loaded only when the "AI Eyes Character" face is active (imported by src/face/mascot/engine.js).
 * Reads:
 *   - window.__musicTelemetry (populated each frame by VisualizerModule in app.js when music plays)
 *   - window.musicPlayer (fallback track metadata + audio clock)
 *   - /api/canvas/data/singalong/lyrics-<slug>.json (cached word-level timings from the Sing Along system;
 *     falls back to estimated timings from track metadata lyrics; never calls paid /api/suno endpoints)
 *
 * Drives:
 *   - Motion-captured full-body dances (clips dance_hiphop / dance_groove / dance_goofy in jambot-mascot.glb, see
 *     NOTICE-mocap.md): the song style picks the clip, the detected tempo sets its playback speed inside a natural range,
 *     and the layer blends in and out of the idle pose, between dances and across the loop point. While one plays the
 *     procedural body layers below are faded out, so the captured movement is never overlaid with a second pelvis sway.
 *     When the clip is missing or does not fit the frame the procedural layers below run exactly as before.
 *   - Tempo- and style-matched procedural dance & performance layers (hip-hop intro head-bob + foot-tap,
 *     slow/mid guitar playing + singing, energetic dance grooves, chill sway) plus authored flourishes
 *     (air_guitar, spin, finger_guns, proud, tie_flip, juggle, weight_shift).
 *   - window.__mascotSingAmp (0..0.92), read by WaveformModule when the AI is NOT speaking so JamBot's
 *     monitor waveform mouth sings cleanly in time with the song's words and immediately yields to speech.
 */

const DEG = Math.PI / 180;

const STYLE_PATTERNS = {
  guitar: /\b(guitar|acoustic|rock|country|folk|blues|ballad|indie|metal|punk|grunge|americana|bluegrass|strum|banjo|alt[-\s]?rock|singer[-\s]?songwriter|unplugged)\b/i,
  hiphop: /\b(hip[-\s]?hop|hiphop|rap|trap|boom[-\s]?bap|boombap|phonk|drill|808|bars|spit|spitting|cypher|freestyle|grime|r&b|rnb|g[-\s]?funk|old[-\s]?school)\b/i,
  dance: /\b(pop|edm|electronic|electro|disco|funk|house|techno|synthwave|dance|party|upbeat|reggae|ska|club|hyperpop|dnb|drum\s*and\s*bass|dubstep|trance|bounce)\b/i,
  chill: /\b(lo[-\s]?fi|lofi|jazz|ambient|chill|soul|piano|classical|downtempo|smooth|instrumental|study|relax|mellow|lullaby)\b/i,
};

const SLOW_HINTS = /\b(slow|ballad|acoustic|soft|gentle|tender|mellow|quiet|unplugged|soulful|lullaby|chill|downtempo)\b/i;

/** Which captured dance(s) a song style uses (guitar keeps the air_guitar clip + strumming layer; no captured dance). */
const CAPTURE_BY_STYLE = { hiphop: ['dance_hiphop'], dance: ['dance_groove', 'dance_goofy'], chill: ['dance_groove'], guitar: [] };
/** Step cadence of each recording, steps per minute (counted from the foot lifts of the clip). The takes are free dances with no
 *  beat grid, so this is the speed at which they read as natural, not a tempo they were played at. */
const CAPTURE_BPM = { dance_groove: 100, dance_hiphop: 100, dance_goofy: 110 };
/** natural playback range: faster looks frantic, slower looks like slow motion */
const CAPTURE_RATE = { min: 0.8, max: 1.3 };
const CAPTURE_RATE_CHILL = { min: 0.75, max: 1.0 };

/**
 * Playback speed of a captured dance for a song at `bpm`: the song's tempo is folded to the octave (x0.5, x1, x2) whose speed
 * is closest to the recording's own cadence, then kept inside the natural range.
 */
export function captureRate(clip, bpm, style) {
  const nominal = CAPTURE_BPM[clip] || 100;
  const b = clamp(Number(bpm) || nominal, 50, 200);
  let best = 1, bestErr = Infinity;
  for (const m of [0.5, 1, 2]) {
    const err = Math.abs(Math.log((b * m) / nominal));
    if (err < bestErr) { bestErr = err; best = (b * m) / nominal; }
  }
  const r = style === 'chill' ? CAPTURE_RATE_CHILL : CAPTURE_RATE;
  return clamp(best, r.min, r.max);
}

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

function clamp(v, lo, hi) { return v < lo ? lo : (v > hi ? hi : v); }

/**
 * Main controller owned by engine.js mount().
 */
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
    this.singAmp = 0;
    this.currentWord = '';
    this.currentLine = '';
    this.lyricSource = 'none';
    this.trackKey = '';
    this.lyricCache = new Map();
    this.lyricTrack = null;
    this.audioAvg = { subBass: 0, fullBass: 0, lowMid: 0, mid: 0, highMid: 0, energy: 0, bpm: 104, samples: 0 };
    this.pendingAudioStyle = '';
    this.pendingStyleTime = 0;
    this.nextFlairAt = 0;
    this.guitarClipActive = false;
    this.lastTrackTime = 0;
    this.lastFlair = '';
    this.time = 0;
    this.capture = '';         // captured dance clip the layer currently asks for ('' = none)
    this.captureRate = 1;
  }

  setStyleOverride(style) {
    const s = String(style || 'auto').toLowerCase();
    if (s === 'auto' || s === 'hiphop' || s === 'guitar' || s === 'dance' || s === 'chill') {
      this.overrideStyle = s;
      return true;
    }
    return false;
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
    this.guitarClipActive = false;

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
    const wantActive = !!(tel && tel.active && !voiceBusy);
    this.active = wantActive;

    // Smooth blend weight in/out so transitions to/from speech or stop are never jerky
    const targetW = wantActive ? 1 : 0;
    const rate = wantActive ? 5.5 : 8.5;
    this.danceW += (targetW - this.danceW) * Math.min(1, dt * rate);
    if (this.danceW < 0.004 && !wantActive) this.danceW = 0;

    if (!tel || !tel.active) {
      this._driveCapture(rig, null);
      this.phase = 'idle';
      this.singAmp = 0;
      this.currentWord = '';
      this.currentLine = '';
      this.guitarClipActive = false;
      this._publishMouth(0);
      return;
    }

    // Track change -> load sing-along lyrics
    if (tel.track && tel.track !== this.trackKey) {
      this._loadLyrics(tel.track, tel.meta);
      this.nextFlairAt = this.time + 7;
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
      if (this.lyricSource === 'none' && this.phase !== 'intro' && this.style === 'guitar' && tel.mid > 0.38) {
        targetSing = clamp((tel.mid - 0.32) * 0.85, 0, 0.42);
      }
      this.singAmp += (targetSing - this.singAmp) * Math.min(1, dt * 16);
      this._publishMouth(this.singAmp > 0.03 ? this.singAmp : 0);
    }

    // Captured full-body dance (released while the voice is busy)
    this._driveCapture(rig, wantActive ? tel : null);

    // Authored clip orchestration (only when dance is active and voice is idle)
    if (wantActive && rig) {
      this._driveClips(rig, tel);
    }
  }

  /** Ask the rig for the captured dance that fits this song, or release the layer (tel null). */
  _driveCapture(rig, tel) {
    if (!rig || typeof rig.setCapture !== 'function') { this.capture = ''; return; }
    let want = '';
    if (tel) {
      const list = CAPTURE_BY_STYLE[this.style] || [];
      want = list[0] || '';
      if (list.length > 1) {
        // pop / EDM: the playful dance when the track is fast and loud, the groove otherwise (sticks until the song changes pace)
        const hot = this.bpm >= 112 && (this.audioAvg.energy || 0) >= 0.5;
        const cold = this.bpm < 104 || (this.audioAvg.energy || 0) < 0.4;
        if (hot) this.captureHot = true; else if (cold) this.captureHot = false;
        want = this.captureHot ? list[1] : list[0];
      }
    }
    const rate = want ? captureRate(want, this.bpm, this.style) : 1;
    // no captured dance for this style, a missing clip, or a frame it does not fit: the procedural layers carry the dance
    this.capture = rig.setCapture(want, rate) ? want : '';
    this.captureRate = rate;
  }

  _publishMouth(val) {
    if (typeof window !== 'undefined') window.__mascotSingAmp = val;
  }

  _driveClips(rig, tel) {
    const os = rig.oneShot;
    const osName = os ? os.getClip().name : '';

    // Guitar style: weave the real air_guitar clip smoothly time-scaled to song tempo!
    if (this.style === 'guitar' && rig.has('air_guitar') && rig.fits('air_guitar')) {
      const wantGuitarClip = this.phase !== 'intro' || tel.currentTime > 3.0;
      if (wantGuitarClip) {
        if (osName === 'air_guitar') {
          // Tempo-match playback speed smoothly (slow ballad ~0.62x, mid ~0.88x, rock ~1.18x)
          const targetRate = clamp((this.bpm / 105) * (this.slow ? 0.78 : 1.0), 0.58, 1.25);
          os.timeScale += (targetRate - os.timeScale) * 0.08;
          this.guitarClipActive = true;
          return;
        }
        if (!os && this.time >= this.nextFlairAt - 2.0) {
          const dur = rig.play(['air_guitar']);
          if (dur > 0) {
            this.guitarClipActive = true;
            this.nextFlairAt = this.time + dur + (this.slow ? 2.5 : 1.4);
          }
          return;
        }
      }
    } else {
      this.guitarClipActive = false;
    }

    // A captured dance already fills the body with movement; a flourish would cross-fade the planted feet into another stance
    // (foot skating), so none start by themselves while it plays (a click or a voice turn still plays its own clip).
    if (this.capture) return;

    // Occasional high-energy / chorus flourishes (never during intro head-bob!)
    if (this.phase === 'intro' || os || this.time < this.nextFlairAt) return;
    const isChorus = /chorus|hook|drop/i.test(this.currentLine || '') || tel.energy > 0.48;
    if (!isChorus && tel.energy < 0.36) return;

    let pool;
    if (this.style === 'hiphop') pool = ['finger_guns', 'proud', 'tie_flip', 'weight_shift'];
    else if (this.style === 'dance') pool = ['spin', 'juggle', 'proud', 'finger_guns', 'laugh'];
    else if (this.style === 'guitar') pool = ['proud', 'weight_shift'];
    else pool = ['weight_shift'];

    const avail = pool.filter((c) => rig.has(c) && rig.fits(c) && c !== this.lastFlair);
    if (!avail.length) return;
    const pick = avail[Math.floor(Math.random() * avail.length)];
    const dur = rig.play([pick], { dur: 2.6 });
    if (dur > 0) {
      this.lastFlair = pick;
      this.nextFlairAt = this.time + dur + (this.style === 'dance' ? 7 : 10) + Math.random() * 5;
    }
  }

  /**
   * Apply procedural dance / head-bob / foot-tap / guitar-strum / singing pose layer on top of rig bones.
   * Called in rig.update() right after the idle alive layer and before clearHead()/floorStep().
   */
  applyPose(rig, X, Y, Z) {
    const w = this.danceW;
    if (w <= 0.004) return;
    const B = rig.bones;
    if (!B) return;

    // Reduce procedural arm/torso override slightly while an authored flourish clip is playing
    const osName = rig.oneShot ? rig.oneShot.getClip().name : '';
    const authoredArms = osName && osName !== 'idle_breathe' && osName !== 'talk_idle' && osName !== 'weight_shift';
    let armW = authoredArms ? w * 0.18 : w;
    let bodyW = authoredArms && osName === 'spin' ? w * 0.2 : w;
    // A captured dance owns the whole body: fade the procedural body / arm layers out with it (no second pelvis sway on top);
    // only the singing head lift below stays. It fades back in as the layer is released (style change, voice turn, music stopped).
    const capW = clamp(rig.cap ? rig.cap.e : 0, 0, 1);     // follows the layer's own fade, also while it is being released
    if (capW > 0) {
      armW *= 1 - capW; bodyW *= 1 - capW;
      const sing = this.phase === 'singing' && this.singAmp > 0.06 ? (0.35 + this.singAmp * 0.65) : 0;
      if (sing > 0) rig.rot(B.Head, X, -sing * 3.5 * DEG * w * capW);
      if (capW >= 0.999) return;
    }

    const p = this.beatPhase;
    const beatSin = Math.sin(p * Math.PI * 2);
    const halfSin = Math.sin(p * Math.PI);       // 2-beat cycle (left/right sway)
    const doubleSin = Math.sin(p * Math.PI * 4); // eighth-note strum / bounce
    // Sharp tap curve: 0 on beat, rises to 1 on the "&" upbeat, snaps back to 0 on the beat
    const tapLift = Math.pow(Math.max(0, Math.sin((p - 0.15) * Math.PI * 2)), 1.6);
    // Sharp head-bob down on the beat (0..1 peaking right on beat + beatPulse boost)
    const bobDown = Math.pow(Math.max(0, Math.cos(p * Math.PI * 2)), 2.2) * 0.72 + this.beatPulse * 0.38;

    const e = clamp(this.audioAvg.energy || 0.35, 0.18, 0.9);
    const intro = this.phase === 'intro';
    const singing = this.phase === 'singing' && this.singAmp > 0.06;
    const singLift = singing ? (0.35 + this.singAmp * 0.65) : 0;

    if (this.style === 'hiphop') {
      // ── HIP-HOP: Intro = cool head-bob + rhythmic foot-tap; Verse/Chorus = full bounce + MC hand chops ──
      const intensity = intro ? 0.55 : (0.85 + e * 0.35);

      // Crisp beat-locked head bob (chin drops DOWN on beat via +X)
      const headBob = bobDown * (intro ? 11.5 : 13.5) * DEG * bodyW;
      const headSway = halfSin * (intro ? 4.5 : 7.0) * DEG * bodyW;
      rig.rot(B.Neck, X, headBob * 0.42);
      rig.rot(B.Head, X, headBob * 0.58 - singLift * 4.5 * DEG * bodyW);
      rig.rot(B.Head, Z, headSway * 0.7);
      rig.rot(B.Head, Y, halfSin * 4.0 * DEG * bodyW);

      // Rhythmic right foot tap (toes lift on "&", tap down on the beat!)
      const footTap = tapLift * (intro ? 16 : 19) * DEG * bodyW;
      rig.rot(B.RightFoot, X, -footTap * 0.72);
      rig.rot(B.RightToeBase, X, -footTap * 0.38);
      // Subtle knee micro-bounce synchronized with beat
      const kneeDip = bobDown * (intro ? 5.5 : 10.5) * DEG * bodyW * intensity;
      rig.rot(B.LeftUpLeg, X, -kneeDip);
      rig.rot(B.LeftLeg, X, kneeDip * 1.9);
      rig.rot(B.LeftFoot, X, -kneeDip * 0.9);
      rig.rot(B.RightUpLeg, X, -kneeDip * 0.7);
      rig.rot(B.RightLeg, X, kneeDip * 1.35);

      // Hip sway + torso groove
      rig.rot(B.Hips, Z, halfSin * (intro ? 2.8 : 5.5) * DEG * bodyW);
      rig.rot(B.Spine1, Z, -halfSin * (intro ? 1.8 : 3.2) * DEG * bodyW);
      rig.rot(B.Spine2, X, bobDown * (intro ? 3.5 : 6.2) * DEG * bodyW);

      // Alternating shoulder drops
      rig.rot(B.LeftShoulder, Z, halfSin * (intro ? 3.5 : 7.5) * DEG * armW);
      rig.rot(B.RightShoulder, Z, halfSin * (intro ? 3.5 : 7.5) * DEG * armW);

      if (intro) {
        // Cool relaxed intro stance: arms casually bent with subtle groove pulse
        rig.rot(B.LeftArm, X, -10 * DEG * armW);
        rig.rot(B.LeftForeArm, X, -24 * DEG * armW);
        rig.rot(B.RightArm, X, -12 * DEG * armW);
        rig.rot(B.RightForeArm, X, -(26 + bobDown * 8) * DEG * armW);
      } else {
        // Full verse/chorus MC groove: right hand pumps on beats/syllables, left hand counter-grooves
        const mcPump = (bobDown * 0.65 + this.wordPulse * 0.55) * 18;
        rig.rot(B.RightArm, X, -(24 + bobDown * 8) * DEG * armW);
        rig.rot(B.RightArm, Z, -8 * DEG * armW);
        rig.rot(B.RightForeArm, X, -(46 + mcPump) * DEG * armW);
        rig.rot(B.RightHand, X, (bobDown * 12 - this.wordPulse * 10) * DEG * armW);

        rig.rot(B.LeftArm, X, -(14 + Math.max(0, -halfSin) * 10) * DEG * armW);
        rig.rot(B.LeftArm, Z, 6 * DEG * armW);
        rig.rot(B.LeftForeArm, X, -(32 + Math.max(0, -beatSin) * 14) * DEG * armW);
      }

    } else if (this.style === 'guitar') {
      // ── GUITAR: Slow/Mid Guitar Playing + Soulful Singing ──
      const slowScale = this.slow ? 0.78 : 1.08;
      const strumWave = this.slow ? beatSin : doubleSin;

      // Soulful side-to-side body sway + gentle knee pulse
      rig.rot(B.Hips, Z, halfSin * 5.2 * DEG * bodyW * slowScale);
      rig.rot(B.Hips, Y, halfSin * 6.5 * DEG * bodyW);
      rig.rot(B.Spine1, Z, -halfSin * 3.0 * DEG * bodyW);
      rig.rot(B.Spine2, X, (3.5 + bobDown * 3.2 * slowScale) * DEG * bodyW);

      // Keeping time with right foot tap
      const gTap = tapLift * (this.slow ? 12 : 16) * DEG * bodyW;
      rig.rot(B.RightFoot, X, -gTap * 0.72);
      rig.rot(B.RightToeBase, X, -gTap * 0.35);
      const gKnee = bobDown * (this.slow ? 4.5 : 7.5) * DEG * bodyW;
      rig.rot(B.LeftUpLeg, X, -gKnee);
      rig.rot(B.LeftLeg, X, gKnee * 1.85);
      rig.rot(B.LeftFoot, X, -gKnee * 0.85);

      // Singing head expression: tilts slightly up & leans into lyrics when singing; nods at fretboard on solo
      if (singing) {
        const lyricTilt = Math.sin(p * Math.PI * 0.5) * 6.5 * DEG * bodyW;
        rig.rot(B.Neck, X, -(3.5 + singLift * 4.0) * DEG * bodyW);
        rig.rot(B.Head, X, (bobDown * 4.5 - singLift * 5.5 + this.wordPulse * 3.5) * DEG * bodyW);
        rig.rot(B.Head, Z, lyricTilt);
      } else {
        // Intro / guitar solo: soulful nod looking slightly toward the guitar neck
        rig.rot(B.Neck, X, (4.0 + bobDown * 5.0) * DEG * bodyW);
        rig.rot(B.Head, X, (3.0 + bobDown * 5.5) * DEG * bodyW);
        rig.rot(B.Head, Y, 7.5 * DEG * bodyW);
        rig.rot(B.Head, Z, halfSin * 5.0 * DEG * bodyW);
      }

      // If air_guitar authored clip is NOT playing (e.g. narrow screen or between loops), pose arms in clear guitar hold + strum!
      if (!authoredArms) {
        // Left arm holds guitar neck out to character's left-front
        rig.rot(B.LeftShoulder, Z, 5 * DEG * armW);
        rig.rot(B.LeftArm, X, -36 * DEG * armW);
        rig.rot(B.LeftArm, Z, 18 * DEG * armW);
        rig.rot(B.LeftArm, Y, -18 * DEG * armW);
        rig.rot(B.LeftForeArm, X, -(52 + Math.sin(p * Math.PI * 0.5) * 8) * DEG * armW);
        rig.rot(B.LeftHand, Z, Math.sin(p * Math.PI) * 10 * DEG * armW);

        // Right arm strums across torso in time with beat / eighth-notes
        const strum = strumWave * (this.slow ? 14 : 20);
        rig.rot(B.RightShoulder, Z, -4 * DEG * armW);
        rig.rot(B.RightArm, X, -32 * DEG * armW);
        rig.rot(B.RightArm, Z, -12 * DEG * armW);
        rig.rot(B.RightArm, Y, 24 * DEG * armW);
        rig.rot(B.RightForeArm, X, -(58 + strum) * DEG * armW);
        rig.rot(B.RightHand, X, strum * 0.7 * DEG * armW);
      } else {
        // Subtle rhythmic strum accent layered gently onto air_guitar clip
        rig.rot(B.RightForeArm, X, strumWave * 6 * DEG * w);
      }

    } else if (this.style === 'dance') {
      // ── DANCE / POP / EDM / FUNK: Energetic full-body groove ──
      const energyMul = intro ? 0.6 : (0.9 + e * 0.45);
      const lTap = Math.pow(Math.max(0, Math.sin(p * Math.PI)), 1.8) * 14 * DEG * bodyW;
      const rTap = Math.pow(Math.max(0, -Math.sin(p * Math.PI)), 1.8) * 14 * DEG * bodyW;

      // Alternating knee bounce & heel/toe taps
      const bounce = bobDown * 11 * DEG * bodyW * energyMul;
      rig.rot(B.LeftUpLeg, X, -bounce);
      rig.rot(B.LeftLeg, X, bounce * 1.9);
      rig.rot(B.LeftFoot, X, -bounce * 0.9 - lTap * 0.6);
      rig.rot(B.RightUpLeg, X, -bounce * 0.95);
      rig.rot(B.RightLeg, X, bounce * 1.85);
      rig.rot(B.RightFoot, X, -bounce * 0.9 - rTap * 0.6);

      // Hip swing + chest groove
      rig.rot(B.Hips, Z, halfSin * 7.5 * DEG * bodyW * energyMul);
      rig.rot(B.Hips, Y, halfSin * 8.0 * DEG * bodyW * energyMul);
      rig.rot(B.Spine1, Z, -halfSin * 5.0 * DEG * bodyW * energyMul);
      rig.rot(B.Spine2, Y, -halfSin * 6.5 * DEG * bodyW * energyMul);
      rig.rot(B.Spine2, X, bobDown * 5.0 * DEG * bodyW);

      // Shoulder shimmy + head groove
      rig.rot(B.LeftShoulder, Z, beatSin * 9 * DEG * armW * energyMul);
      rig.rot(B.RightShoulder, Z, beatSin * 9 * DEG * armW * energyMul);
      rig.rot(B.Neck, X, bobDown * 4.5 * DEG * bodyW);
      rig.rot(B.Head, X, (bobDown * 7.5 - singLift * 4.5) * DEG * bodyW);
      rig.rot(B.Head, Z, -halfSin * 7.5 * DEG * bodyW);

      // Swinging dance arms (opposite phase left/right!)
      const lArm = Math.max(0, halfSin) * 26 * energyMul;
      const rArm = Math.max(0, -halfSin) * 26 * energyMul;
      rig.rot(B.LeftArm, X, -(18 + lArm) * DEG * armW);
      rig.rot(B.LeftArm, Z, (10 + bobDown * 6) * DEG * armW);
      rig.rot(B.LeftForeArm, X, -(38 + bobDown * 18) * DEG * armW);

      rig.rot(B.RightArm, X, -(18 + rArm) * DEG * armW);
      rig.rot(B.RightArm, Z, -(10 + bobDown * 6) * DEG * armW);
      rig.rot(B.RightForeArm, X, -(38 + bobDown * 18) * DEG * armW);

    } else {
      // ── CHILL / LO-FI / JAZZ: Smooth sway, soft head-nod, subtle foot-tap ──
      rig.rot(B.Hips, Z, halfSin * 3.8 * DEG * bodyW);
      rig.rot(B.Spine1, Z, -halfSin * 2.4 * DEG * bodyW);
      rig.rot(B.Spine2, X, bobDown * 2.8 * DEG * bodyW);
      rig.rot(B.Neck, X, bobDown * 3.2 * DEG * bodyW);
      rig.rot(B.Head, X, (bobDown * 5.2 - singLift * 4.0) * DEG * bodyW);
      rig.rot(B.Head, Z, halfSin * 5.5 * DEG * bodyW);

      // Soft right toe tap
      const cTap = tapLift * 11 * DEG * bodyW;
      rig.rot(B.RightFoot, X, -cTap * 0.65);
      rig.rot(B.RightToeBase, X, -cTap * 0.35);

      // Relaxed swaying arms
      rig.rot(B.LeftArm, X, -(10 + Math.sin(p * Math.PI) * 5) * DEG * armW);
      rig.rot(B.LeftForeArm, X, -(22 + bobDown * 8) * DEG * armW);
      rig.rot(B.RightArm, X, -(10 - Math.sin(p * Math.PI) * 5) * DEG * armW);
      rig.rot(B.RightForeArm, X, -(22 + bobDown * 8) * DEG * armW);
    }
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
      capture: this.capture,
      captureRate: +this.captureRate.toFixed(2),
    };
  }
}
