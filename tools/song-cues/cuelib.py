"""Pure logic for song cue sheets (schema v1). No numpy/torch: unit-testable anywhere.

A cue sheet is served next to other canvas _data files, so it must never carry
lyrics text, prompts, titles or client names. Only numbers and fixed enums.
"""
import difflib
import json
import re
from statistics import median

STYLES = ("hiphop", "rock", "metal", "country", "pop", "electronic", "reggae", "jazz",
          "funk", "ballad", "chill", "other")
KINDS = ("intro", "verse", "build", "hook", "bridge", "solo", "instrumental", "breakdown", "outro")
LEAD_INSTS = ("guitar", "drums", "piano", "horns", "synth", "bass")
STEP = 0.5  # seconds per envelope frame (2 Hz)
MAX_BYTES = 12 * 1024


def slugify(filename):
    """Same rule as the sing-along page: extension off, [^a-zA-Z0-9-_] -> _, 80 chars."""
    stem = re.sub(r"\.[^./]+$", "", filename)
    return re.sub(r"[^a-zA-Z0-9\-_]", "_", stem)[:80]


# ── style ────────────────────────────────────────────────────────────────────
_STYLE_PATTERNS = [
    ("metal", r"metal|djent|thrash"),
    ("rock", r"pop[- ]punk|punk|rock|grunge"),
    ("hiphop", r"hip[- ]?hop|boom[- ]?bap|\btrap\b|\brap\b|drill"),
    ("country", r"country|bluegrass|americana|honky"),
    ("reggae", r"reggae|dancehall|\bska\b|\bdub\b"),
    ("jazz", r"jazz|swing|big band|bebop"),
    ("funk", r"funk|disco"),
    ("electronic", r"electronic|\bedm\b|house|techno|trance|synthwave|drum and bass|dubstep"),
    ("ballad", r"ballad"),
    ("chill", r"lo-?fi|chill|ambient|downtempo"),
    ("pop", r"\bpop\b|power-pop"),
]


def style_from_text(text):
    """Earliest style word in the text wins (prompts lead with the genre). None if no word."""
    low = (text or "").lower()
    best = None
    for style, pat in _STYLE_PATTERNS:
        m = re.search(pat, low)
        if m and (best is None or m.start() < best[0]):
            best = (m.start(), style)
    return best[1] if best else None


def pick_style(prompt_style, genre):
    """-> (style|None, source). The Suno prompt beats the guessed metadata genre."""
    s = style_from_text(prompt_style)
    if s:
        return s, "suno-style-prompt"
    if genre and genre.strip().lower() != "unknown":
        s = style_from_text(genre)
        return (s or "other"), "metadata-genre-guess"
    return None, "unknown"


# ── lyrics -> sections ───────────────────────────────────────────────────────
def header_kind(header):
    """Section kind for a [bracket] line, or None when it is only a performance note."""
    h = header.strip().lower()
    name = re.split(r"\s*[-:–—,.(]\s*", h, maxsplit=1)[0].strip()
    if "solo" in h:
        return "solo"
    if re.match(r"(last |final )?(hook|chorus|refrain)|final$|drop\b|payoff", name):
        return "hook"
    for pat, kind in ((r"intro", "intro"), (r"verse", "verse"), (r"pre|build", "build"),
                      (r"bridge", "bridge"), (r"instrumental|interlude", "instrumental"),
                      (r"break", "breakdown"), (r"outro|end", "outro")):
        if re.match(pat, name):
            return kind
    return None


def _norm(word):
    return re.sub(r"[^\w']", "", word.lower()).replace("'", "")


def parse_lyrics(text):
    """-> [{kind, tokens}] in song order. Unknown bracket notes stay inside the block."""
    blocks = [{"kind": None, "tokens": []}]
    for part in re.split(r"(\[[^\]]*\])", text or ""):
        if part.startswith("["):
            kind = header_kind(part[1:-1])
            if kind:
                blocks.append({"kind": kind, "tokens": []})
        else:
            part = re.sub(r"\([^)]*\)", " ", part)
            blocks[-1]["tokens"] += [t for t in (_norm(w) for w in part.split()) if t]
    if not blocks[0]["tokens"]:
        blocks.pop(0)
    return blocks


def timed_words(timing):
    """Flatten a singalong file -> [(token, t0, t1)]. Guessed ('estimated') timings are refused."""
    if not timing or timing.get("source") not in ("suno", "aligned", "lrc", "manual"):
        return []
    off = float(timing.get("offset") or 0)
    out = []
    for line in timing.get("lines") or []:
        for w in line.get("words") or []:
            tok = _norm(re.sub(r"\[[^\]]*\]?|[^\s\[]*\]", " ", w.get("w", "")))
            if tok and w.get("t0") is not None and w.get("t1") is not None:
                out.append((tok, float(w["t0"]) + off, float(w["t1"]) + off))
    return out


def align_blocks(blocks, words, min_frac=0.34):
    """In-order fuzzy match of block tokens to timed words.

    -> per block (t_first, t_last) or None. A block with too little matching text is None.
    """
    lyr, owner = [], []
    for i, b in enumerate(blocks):
        lyr += b["tokens"]
        owner += [i] * len(b["tokens"])
    hits = [[] for _ in blocks]
    sm = difflib.SequenceMatcher(a=lyr, b=[w[0] for w in words], autojunk=False)
    for a, b, size in sm.get_matching_blocks():
        for k in range(size):
            # a lone 1-word match is noise ("the", "yeah")
            if size >= 2:
                hits[owner[a + k]].append((words[b + k][1], words[b + k][2], a + k))
    out = []
    for i, b in enumerate(blocks):
        n = len(b["tokens"])
        if not n or len(hits[i]) < max(min(2, n), min_frac * n):
            out.append(None)
        else:
            out.append((hits[i][0][0], max(h[1] for h in hits[i])))
    return out


def lyric_sections(lyrics, timing, duration, gap_min=6.0):
    """Sections from lyric markers timed by the word timings. [] when either is missing."""
    blocks = parse_lyrics(lyrics)
    words = timed_words(timing)
    if not words or not any(b["kind"] for b in blocks):
        return []
    spans = align_blocks(blocks, words)
    marks = []  # (t0, t_voice_end, kind)
    prev_end, pending = 0.0, []
    for b, sp in zip(blocks, spans):
        if not b["tokens"]:
            if b["kind"]:
                pending.append(b["kind"])
            continue
        if not sp:
            continue  # text we could not place: claim nothing
        start = max(sp[0], prev_end)
        if pending and start - prev_end >= 1.5:
            # several wordless markers in one gap cannot be told apart: keep the first
            marks.append((prev_end, prev_end, pending[0]))
        pending = []
        if b["kind"]:
            marks.append((start, sp[1], b["kind"]))
        prev_end = max(prev_end, sp[1])
    if pending and duration - prev_end >= 1.5:
        marks.append((prev_end, prev_end, pending[-1]))
    if not marks:
        return []
    out = []
    for i, (t0, vend, kind) in enumerate(marks):
        nxt = marks[i + 1][0] if i + 1 < len(marks) else duration
        sung = kind in ("verse", "hook", "bridge", "build")  # others may run wordless
        if sung and nxt - vend >= gap_min and vend > t0:
            out.append({"t0": t0, "t1": vend, "kind": kind, "src": "lyrics"})
            out.append({"t0": vend, "t1": nxt, "kind": "instrumental", "src": "audio"})
        else:
            out.append({"t0": t0, "t1": nxt, "kind": kind, "src": "lyrics"})
    if out[0]["t0"] >= 2.0:
        out.insert(0, {"t0": 0.0, "t1": out[0]["t0"], "kind": "intro", "src": "audio"})
    else:
        out[0]["t0"] = 0.0
    merged = []
    for s in out:
        if s["t1"] - s["t0"] < 0.5:
            continue
        if merged and s["kind"] == merged[-1]["kind"] and s["kind"] in ("intro", "outro"):
            merged[-1] = dict(merged[-1], t1=s["t1"], src=s["src"])  # audio lead-in + its marker
        else:
            merged.append(s)
    return merged


# ── audio-only sections and builds ───────────────────────────────────────────
def _mean(xs):
    return sum(xs) / len(xs) if xs else 0.0


def _slice(env, t0, t1):
    return env[int(t0 / STEP):max(int(t0 / STEP) + 1, int(round(t1 / STEP)))]


def audio_sections(boundaries, duration, energy, vocal):
    """Segments from novelty boundaries. Only what audio can show is named; else kind None."""
    cuts = [0.0] + [t for t in boundaries if 4 <= t <= duration - 4] + [duration]
    overall = median(energy) if energy else 0
    out = []
    for i, (t0, t1) in enumerate(zip(cuts, cuts[1:])):
        v, e = _mean(_slice(vocal, t0, t1)), _mean(_slice(energy, t0, t1))
        kind = None
        if v < 0.15:
            kind = "intro" if i == 0 else "outro" if t1 >= duration else "instrumental"
        if kind == "instrumental" and e < 0.55 * overall:
            kind = "breakdown"
        out.append({"t0": t0, "t1": t1, "kind": kind, "src": "audio"})
    return out


def add_build(sections, energy):
    """Carve a 'build' out of the run-up to the first big moment, only if energy really rises."""
    if any(s["kind"] == "build" for s in sections) or not energy:
        return sections
    big = next((s for s in sections if s["kind"] == "hook" and s["t0"] >= 6), None)
    if big:
        peak_at = big["t0"]
    else:  # first sustained jump into the top of the song's energy
        hi = sorted(energy)[int(len(energy) * 0.7)]
        peak_at = next((i * STEP for i in range(12, len(energy) - 6)
                        if _mean(energy[i:i + 6]) >= hi and _mean(energy[i - 8:i]) < 0.7 * hi), None)
    if peak_at is None:
        return sections
    best = None
    for length in (16, 12, 8, 6):
        ramp = _slice(energy, max(0, peak_at - length), peak_at)
        if len(ramp) < length:  # half the window at 2 Hz
            continue
        third = len(ramp) // 3
        a, b, c = _mean(ramp[:third]), _mean(ramp[third:-third]), _mean(ramp[-third:])
        if c - a >= 15 and a <= b <= c:
            best = max(0.0, peak_at - length)
            break
    if best is None:
        return sections
    out = []
    for s in sections:
        if s["t1"] <= best or s["t0"] >= peak_at:
            out.append(s)
            continue
        if best - s["t0"] >= 2:
            out.append(dict(s, t1=best))
        else:
            best = s["t0"]
        if not out or out[-1]["kind"] != "build":
            out.append({"t0": best, "t1": peak_at, "kind": "build", "src": "audio"})
        if s["t1"] - peak_at >= 2:
            out.append(dict(s, t0=peak_at))
    return out


def section_energy(sections, energy):
    for s in sections:
        s["energy"] = round(min(1.0, _mean(_slice(energy, s["t0"], s["t1"])) / 100), 2)
        s["t0"], s["t1"] = round(s["t0"], 2), round(s["t1"], 2)
    return sections


# ── leads from per-stem loudness ─────────────────────────────────────────────
# A stem leads when the voice is out of the way and the stem holds this share of the mix RMS.
LEAD_RULES = {"guitar": 0.45, "piano": 0.45, "other": 0.55, "bass": 0.75, "drums": 0.80}
VOCAL_QUIET = 0.25


def stem_ratios(stems, mix):
    """Per-frame stem RMS / mix RMS, zeroed where the mix itself is near silent."""
    floor = 0.08 * (sorted(mix)[int(len(mix) * 0.95)] if mix else 0)
    return {k: [min(1.0, x / m) if m > floor else 0.0 for x, m in zip(v, mix)]
            for k, v in stems.items()}


def find_leads(ratios, other_label=None, min_frames=4):
    """-> [{t0,t1,inst,conf}]. `other_label(t0,t1)` names the synth/horns stem or returns None."""
    n = min((len(v) for v in ratios.values()), default=0)
    frame = []
    for i in range(n):
        if ratios["vocals"][i] >= VOCAL_QUIET:
            frame.append(None)
            continue
        melodic = [k for k in ("guitar", "piano", "other") if ratios[k][i] >= LEAD_RULES[k]]
        if melodic:
            frame.append(max(melodic, key=lambda k: ratios[k][i]))
        elif ratios["drums"][i] >= LEAD_RULES["drums"]:
            frame.append("drums")
        elif ratios["bass"][i] >= LEAD_RULES["bass"]:
            frame.append("bass")
        else:
            frame.append(None)
    # close 1-2 frame holes inside a run
    for i in range(1, n - 1):
        for hole in (1, 2):
            if i + hole < n and frame[i - 1] and frame[i - 1] == frame[i + hole] and frame[i] != frame[i - 1]:
                frame[i:i + hole] = [frame[i - 1]] * hole
    out, i = [], 0
    while i < n:
        j = i
        while j < n and frame[j] == frame[i]:
            j += 1
        k = frame[i]
        if k and j - i >= min_frames:
            t0, t1 = i * STEP, j * STEP
            conf = _mean(ratios[k][i:j]) * (1 - _mean(ratios["vocals"][i:j]))
            inst = k
            if k == "other":
                inst = other_label(t0, t1) if other_label else None
            if inst:
                out.append({"t0": t0, "t1": t1, "inst": inst, "conf": round(min(1.0, conf), 2)})
        i = j
    return out


def presence(ratio):
    """0-1: share of audible frames where the stem carries a real part of the mix."""
    return round(sum(r >= 0.25 for r in ratio) / len(ratio), 2) if ratio else 0.0


# ── beats / energy / hits ────────────────────────────────────────────────────
def beat_stats(beats, downbeats):
    """-> (bpm, conf, downbeat_mod4). conf = share of intervals within 8% of the median."""
    if len(beats) < 4:
        return None, 0.0, None
    iv = [b - a for a, b in zip(beats, beats[1:])]
    med = median(iv)
    if med <= 0:
        return None, 0.0, None
    conf = sum(abs(x - med) <= 0.08 * med for x in iv) / len(iv)
    mods = [min(range(len(beats)), key=lambda i: abs(beats[i] - d)) % 4 for d in downbeats]
    down = None
    if len(mods) >= 2:
        top = max(set(mods), key=mods.count)
        if mods.count(top) / len(mods) >= 0.7:
            down = top
    return round(60 / med, 1), round(conf, 2), down


def normalise_energy(rms):
    if not rms:
        return []
    ref = sorted(rms)[int(len(rms) * 0.95)] or max(rms) or 1
    return [int(round(min(1.0, x / ref) * 100)) for x in rms]


def find_hits(energy, onset, limit=24, spacing=2.0):
    """Drops (quiet -> loud), stops (loud -> silent) and outlier accents. onset is per frame."""
    cand = []
    if onset:
        m = _mean(onset)
        sd = _mean([(x - m) ** 2 for x in onset]) ** 0.5
    for i in range(4, len(energy) - 1):
        before, now = _mean(energy[i - 4:i]), _mean(energy[i:i + 2])
        if now - before >= 35:
            cand.append((now - before, i * STEP))
        elif before >= 45 and now <= 12:
            cand.append((before - now, i * STEP))
        elif onset and sd and i < len(onset) and onset[i] > m + 3 * sd and energy[i] - before >= 15:
            cand.append((energy[i] - before, i * STEP))
    keep = []
    for _, t in sorted(cand, reverse=True):
        if len(keep) < limit and all(abs(t - k) >= spacing for k in keep):
            keep.append(t)
    return sorted(round(t, 2) for t in keep)


# ── schema ───────────────────────────────────────────────────────────────────
TOP_KEYS = ("v", "slug", "duration", "bpm", "bpm_conf", "beat0", "beats", "downbeat", "style",
            "instruments", "energy", "sections", "leads", "hits", "sources")
# src_bytes: size of the audio analysed; the server ignores a sheet without a match.
# made_by: "quick" on a sheet of services/quick_cues.py, absent on a sheet of make_cues.py.
OPTIONAL_KEYS = ("src_bytes", "made_by")


def validate(cue):
    """-> list of problems (empty = valid)."""
    if not isinstance(cue, dict):
        return ["not an object"]
    bad = [f"missing {k}" for k in TOP_KEYS if k not in cue]
    bad += [f"unexpected key {k}" for k in cue if k not in TOP_KEYS + OPTIONAL_KEYS]
    if bad:
        return bad
    if "src_bytes" in cue and (type(cue["src_bytes"]) is not int or cue["src_bytes"] <= 0):
        bad.append("src_bytes")
    if cue["v"] != 1:
        bad.append("v")
    if not re.fullmatch(r"[a-zA-Z0-9\-_]{1,80}", str(cue["slug"])):
        bad.append("slug")
    dur = cue["duration"]
    if not isinstance(dur, (int, float)) or dur <= 0:
        return bad + ["duration"]
    if cue["style"] is not None and cue["style"] not in STYLES:
        bad.append("style")
    if not 0 <= cue["bpm_conf"] <= 1:
        bad.append("bpm_conf")
    if cue["downbeat"] not in (None, 0, 1, 2, 3):
        bad.append("downbeat")
    for key in ("beats", "hits"):
        v = cue[key]
        if v != sorted(v) or any(not 0 <= t <= dur + 0.5 for t in v):
            bad.append(key)
    if any(not isinstance(e, int) or not 0 <= e <= 100 for e in cue["energy"]):
        bad.append("energy")
    if any(not 0 <= x <= 1 for x in cue["instruments"].values()):
        bad.append("instruments")
    last = 0.0
    for s in cue["sections"]:
        if (s.get("kind") is not None and s["kind"] not in KINDS) or s.get("src") not in ("lyrics", "audio") \
                or not last - 0.05 <= s["t0"] < s["t1"] <= dur + 0.5 or not 0 <= s.get("energy", -1) <= 1 \
                or set(s) - {"t0", "t1", "kind", "energy", "src"}:
            bad.append("section")
            break
        last = s["t1"]
    for ld in cue["leads"]:
        if ld.get("inst") not in LEAD_INSTS or not 0 <= ld["t0"] < ld["t1"] <= dur + 0.5 \
                or not 0 <= ld.get("conf", -1) <= 1 or set(ld) - {"t0", "t1", "inst", "conf"}:
            bad.append("lead")
            break
    if not isinstance(cue["sources"], dict) or any(len(str(v)) > 40 for v in cue["sources"].values()):
        bad.append("sources")  # short fixed labels only: no room for lyrics or prompts
    return bad


def lyric_based(cue):
    return any(s.get("src") == "lyrics" for s in (cue or {}).get("sections") or [])


def short_decode(decoded, container):
    """True when the audio that decodes is clearly shorter than the header says (half-copied file)."""
    return bool(container) and container - decoded > max(1.0, 0.02 * container)


def dumps(cue):
    return json.dumps(cue, separators=(",", ":"))


def fit_size(cue, limit=MAX_BYTES):
    """Very long tracks: halve the energy rate, then drop weakest leads, to stay under limit."""
    if len(dumps(cue)) > limit and cue["sources"].get("energy_hz") != "1":   # halved once only
        cue["energy"] = cue["energy"][::2]
        cue["sources"]["energy_hz"] = "1"
    while len(dumps(cue)) > limit and cue["leads"]:
        cue["leads"].remove(min(cue["leads"], key=lambda x: x["conf"]))
    while len(dumps(cue)) > limit and cue["beats"]:
        cue["beats"] = cue["beats"][: int(len(cue["beats"]) * 0.9)]
        cue["sources"]["beats_truncated"] = "yes"
    return cue
