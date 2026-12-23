#!/usr/bin/env python3
"""Build cue sheets (cues-<slug>.json) for one tenant's generated_music folder.

Runs on a box with torch + demucs + beat_this + transformers (not in the OVU container).
Two stages so tuning never repeats the heavy work:
  extract : audio -> features/<slug>.json   (demucs htdemucs_6s stems, beat_this, CLAP)
  build   : features + lyrics/timings/style -> out/cues-<slug>.json  (cuelib, pure)

  make_cues.py --music DIR --singalong DIR --work DIR [--styles styles.json]
               [--stage all|extract|build] [--jobs 6] [--threads 5] [--only a.mp3 ...]
One --work dir per tenant: features and cues are never shared between tenants.
"""
import argparse
import json
import multiprocessing as mp
import os
import subprocess
import sys
import time
import traceback
from concurrent.futures import ProcessPoolExecutor, as_completed
from concurrent.futures.process import BrokenProcessPool
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import cuelib  # noqa: E402

AUDIO = {".mp3", ".wav", ".ogg", ".m4a", ".webm"}
SR = 44100
OTHER_PROMPTS = {
    "synth": "a synthesizer playing a melody", "horns": "a brass horn section playing",
    "strings": "violins and strings playing", "organ": "an organ playing",
    "noise": "sound effects and ambient noise",
}
_M = {}


def atomic_write(path, text):
    tmp = path.with_name(path.name + ".part")
    tmp.write_text(text)
    os.replace(tmp, path)


def load_audio(path, sr, channels):
    import numpy as np
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(path), "-f", "f32le", "-ac", str(channels),
                          "-ar", str(sr), "-"], check=True, capture_output=True, timeout=600).stdout
    return np.frombuffer(raw, dtype=np.float32).reshape(-1, channels).T.copy()


def container_seconds(path):
    """Duration the file's header claims, or None."""
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0",
                          str(path)], capture_output=True, text=True, timeout=120).stdout.strip()
    try:
        return float(out)
    except ValueError:
        return None


def check_length(path, decoded_seconds):
    claimed = container_seconds(path)
    if cuelib.short_decode(decoded_seconds, claimed):
        raise ValueError(f"truncated audio: {decoded_seconds:.1f}s decodes of {claimed:.1f}s; copy it again")


def envelope(x, sr):
    import numpy as np
    hop = int(sr * cuelib.STEP)
    return [float(np.sqrt(np.mean(x[..., i:i + hop] ** 2))) for i in range(0, x.shape[-1], hop)]


def init_worker(threads):
    os.environ["OMP_NUM_THREADS"] = str(threads)
    import torch
    torch.set_num_threads(threads)
    from beat_this.inference import Audio2Beats
    from demucs.pretrained import get_model
    from transformers import ClapModel, ClapProcessor
    _M["demucs"] = get_model("htdemucs_6s").eval()
    _M["beats"] = Audio2Beats(checkpoint_path="final0", device="cpu", dbn=False)
    _M["clap"] = ClapModel.from_pretrained("laion/clap-htsat-fused").eval()
    _M["proc"] = ClapProcessor.from_pretrained("laion/clap-htsat-fused")


def clap_other(stem48):
    """Label each 5 s window of the 'other' stem. -> [{label, p}]"""
    import torch
    win, out = 5 * 48000, []
    text = _M["proc"](text=list(OTHER_PROMPTS.values()), return_tensors="pt", padding=True)
    for i in range(0, len(stem48), win):
        chunk = stem48[i:i + win]
        a = _M["proc"](audio=chunk, sampling_rate=48000, return_tensors="pt")
        with torch.no_grad():
            p = _M["clap"](**text, **a).logits_per_audio[0].softmax(-1)
        j = int(p.argmax())
        out.append({"label": list(OTHER_PROMPTS)[j], "p": round(float(p[j]), 3)})
    return out


def novelty_boundaries(y, sr):
    import librosa
    import numpy as np
    hop = 2048
    feat = np.vstack([librosa.util.normalize(librosa.feature.chroma_stft(y=y, sr=sr, hop_length=hop), axis=0),
                      librosa.util.normalize(librosa.feature.mfcc(y=y, sr=sr, hop_length=hop, n_mfcc=13), axis=1)])
    k = max(2, min(10, int(len(y) / sr / 18) + 1))
    if feat.shape[1] <= k * 4:
        return []
    b = librosa.segment.agglomerative(feat, k)
    return [round(float(t), 2) for t in librosa.frames_to_time(b, sr=sr, hop_length=hop)[1:]]


def extract(path):
    import librosa
    import numpy as np
    import soxr
    import torch
    from demucs.apply import apply_model
    t_start = time.time()
    wav = load_audio(path, SR, 2)
    mono = wav.mean(0)
    dur = wav.shape[1] / SR
    check_length(path, dur)
    model = _M["demucs"]
    x = torch.from_numpy(wav)
    ref = x.mean(0)
    mean, std = ref.mean(), ref.std() + 1e-8
    with torch.no_grad():
        est = apply_model(model, ((x - mean) / std)[None], device="cpu", split=True,
                          overlap=0.1, shifts=0, progress=False)[0]
    est = est * std + mean
    stems = {n: est[i].mean(0).cpu().numpy() for i, n in enumerate(model.sources)}
    beats, downs = _M["beats"](mono, SR)
    y22 = soxr.resample(mono, SR, 22050)
    hop = 512
    onset = librosa.onset.onset_strength(y=y22, sr=22050, hop_length=hop)
    per = 22050 * cuelib.STEP / hop
    onset_env = [float(onset[int(i * per):int((i + 1) * per)].max(initial=0)) for i in range(int(len(onset) / per))]
    _, lib_beats = librosa.beat.beat_track(onset_envelope=onset, sr=22050, hop_length=hop, units="time")
    bt = librosa.frames_to_time(np.arange(len(onset)), sr=22050, hop_length=hop)

    def strength(ts):
        vals = [onset[(bt >= t - 0.05) & (bt <= t + 0.05)].max(initial=0) for t in ts]
        return float(np.mean(vals) / (onset.mean() + 1e-9)) if vals else 0.0

    half = float(np.median(np.diff(beats)) / 2) if len(beats) > 2 else 0
    return {
        "duration": round(dur, 2),
        "mix": envelope(mono, SR),
        "stems": {k: envelope(v, SR) for k, v in stems.items()},
        "beats": [round(float(b), 3) for b in beats],
        "downbeats": [round(float(b), 3) for b in downs],
        "onset": [round(v, 2) for v in onset_env],
        "boundaries": novelty_boundaries(y22, 22050),
        "other_clap": clap_other(soxr.resample(stems["other"], SR, 48000)),
        "qa": {"on_beat": strength(beats), "off_beat": strength([b + half for b in beats]),
               "librosa_beats": [round(float(b), 3) for b in lib_beats]},
        "seconds": round(time.time() - t_start, 1),
    }


def build_cue(slug, feat, meta, timing, style_prompt):
    """Pure: features + per-song context -> cue dict."""
    dur = feat["duration"]
    mix = feat["mix"]
    energy = cuelib.normalise_energy(mix)
    ratios = cuelib.stem_ratios(feat["stems"], mix)

    def other_label(t0, t1):
        wins = feat["other_clap"][int(t0 // 5):int((t1 - 0.01) // 5) + 1]
        good = [w["label"] for w in wins if w["label"] in ("synth", "horns") and w["p"] >= 0.5]
        return max(set(good), key=good.count) if len(good) * 2 > len(wins) else None

    beats = [round(b, 2) for b in feat["beats"] if b <= dur]
    bpm, conf, down = cuelib.beat_stats(beats, feat["downbeats"])
    lyrics = (meta or {}).get("lyrics") or ""
    sections = cuelib.lyric_sections(lyrics, timing, dur)
    sec_src = "lyrics+word-timings"
    if not sections:
        sections = cuelib.audio_sections(feat["boundaries"], dur, energy, ratios["vocals"])
        sec_src = "audio-novelty (kind null if unknown)"
    sections = cuelib.section_energy(cuelib.add_build(sections, energy), energy)
    style, style_src = cuelib.pick_style(style_prompt, (meta or {}).get("genre"))
    inst = {k: cuelib.presence(ratios[k]) for k in ("guitar", "drums", "bass", "piano", "vocals")}
    oc, other = feat["other_clap"], cuelib.presence(ratios["other"])
    for name in ("synth", "horns"):
        share = sum(w["label"] == name and w["p"] >= 0.5 for w in oc) / len(oc) if oc else 0
        inst[name] = round(share * other, 2)
    cue = {
        "v": 1, "slug": slug, "duration": dur, "bpm": bpm, "bpm_conf": conf,
        "beat0": beats[0] if beats else None, "beats": beats, "downbeat": down, "style": style,
        "instruments": inst, "energy": energy, "sections": sections,
        "leads": cuelib.find_leads(ratios, other_label),
        "hits": cuelib.find_hits(energy, feat["onset"]),
        "sources": {"beats": "beat_this" if beats else "none", "stems": "demucs htdemucs_6s",
                    "synth_horns": "clap on other stem", "style": style_src,
                    "sections": sec_src if sections else "none"},
    }
    return cuelib.fit_size(cue)


def _extract_one(job):
    path, dest = job
    try:
        size = path.stat().st_size
        feat = extract(path)
        if path.stat().st_size != size:
            raise ValueError("audio changed while it was analysed (still being copied?)")
        atomic_write(dest, json.dumps(feat))
        return path.name, None
    except Exception:
        return path.name, traceback.format_exc(limit=3)


def run_pool(todo, jobs, threads, init=init_worker, work=_extract_one):
    """Yield work() results. A worker that cannot start (or dies) stops the run: multiprocessing.Pool
    would respawn it for ever."""
    pool = ProcessPoolExecutor(min(jobs, len(todo)), mp_context=mp.get_context("spawn"),
                               initializer=init, initargs=(threads,))
    try:
        for done in as_completed([pool.submit(work, job) for job in todo]):
            yield done.result()
    except BrokenProcessPool:
        raise SystemExit("ERROR: an analysis worker could not start or died (see the traceback above: "
                         "missing package or model, or out of memory). Finished songs are kept.")
    finally:
        pool.shutdown(cancel_futures=True)


def feature_path(feats, slug, path):
    """Cache key = slug + audio size: a reused file name never gets the old song's features."""
    return feats / f"{slug}.{path.stat().st_size}.json"


def retire(sheet):
    """Keep a stale sheet under another name; nothing is deleted."""
    os.replace(sheet, sheet.with_name(f"{sheet.name}.stale-{time.time_ns()}.old"))


def read_json(path, default):
    try:
        return json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return default


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--music", required=True, type=Path)
    ap.add_argument("--singalong", type=Path)
    ap.add_argument("--work", required=True, type=Path)
    ap.add_argument("--styles", type=Path, help="{filename: suno style prompt}")
    ap.add_argument("--stage", default="all", choices=("all", "extract", "build"))
    ap.add_argument("--jobs", type=int, default=4)
    ap.add_argument("--threads", type=int, default=4)
    ap.add_argument("--only", nargs="*")
    ap.add_argument("--missing", action="store_true", help="only songs with no sheet for this exact audio")
    ap.add_argument("--allow-lyric-downgrade", action="store_true",
                    help="let an audio-only sheet replace a lyric-based one for the same audio")
    a = ap.parse_args()
    feats, out = a.work / "features", a.work / "out"
    feats.mkdir(parents=True, exist_ok=True)
    out.mkdir(parents=True, exist_ok=True)
    songs, seen, skipped = [], {}, {}
    for p in sorted(a.music.iterdir()):
        if not p.is_file() or p.suffix.lower() not in AUDIO or (a.only and p.name not in a.only):
            continue
        slug = cuelib.slugify(p.name)
        if slug in seen:
            skipped[p.name] = f"slug collides with {seen[slug]}"
            continue
        seen[slug] = p.name
        sheet = out / f"cues-{slug}.json"
        old = read_json(sheet, None)
        if old and old.get("src_bytes") not in (None, p.stat().st_size):
            retire(sheet)  # the name now holds other audio
            old = None
        if not (a.missing and old and old.get("src_bytes") and old.get("made_by") != "quick"):
            songs.append((p, slug))

    if a.stage in ("all", "extract"):
        todo = [(p, feature_path(feats, s, p)) for p, s in songs if not feature_path(feats, s, p).exists()]
        # longest first, so one long track does not finish alone at the end
        todo.sort(key=lambda j: -j[0].stat().st_size)
        print(f"extract: {len(todo)} of {len(songs)}", flush=True)
        if todo:
            for n, (name, err) in enumerate(run_pool(todo, a.jobs, a.threads), 1):
                print(f"[{n}/{len(todo)}] {name} {'FAIL ' + err if err else 'ok'}", flush=True)
                if err:
                    skipped[name] = "extract failed: " + err.strip().splitlines()[-1][:160]

    if a.stage in ("all", "build"):
        meta = read_json(a.music / "generated_metadata.json", {})
        styles = read_json(a.styles, {}) if a.styles else {}
        built = 0
        for p, slug in songs:
            feat = read_json(feature_path(feats, slug, p), None)
            if not feat:
                skipped.setdefault(p.name, "no features (decode/extract failed)")
                continue
            timing = None
            if a.singalong:
                for s in (slug, slug.lower()):
                    timing = timing or read_json(a.singalong / f"lyrics-{s}.json", None)
            try:
                cue = build_cue(slug, feat, meta.get(p.name), timing, styles.get(p.name))
                cue["src_bytes"] = p.stat().st_size
                problems = cuelib.validate(cue)
            except Exception as exc:
                problems = [repr(exc)]
            if problems:
                skipped[p.name] = "invalid: " + ", ".join(problems)[:160]
                continue
            sheet = out / f"cues-{slug}.json"
            old = read_json(sheet, None)
            if not a.allow_lyric_downgrade and cuelib.lyric_based(old) and old.get("made_by") != "quick" \
                    and not cuelib.lyric_based(cue):
                skipped[p.name] = "kept the lyric-based sheet (no lyrics or timings this time)"
                continue
            atomic_write(sheet, cuelib.dumps(cue))
            built += 1
        print(f"build: {built} cue sheets, {len(skipped)} skipped", flush=True)
    atomic_write(a.work / "skipped.json", json.dumps(skipped, indent=1))


if __name__ == "__main__":
    main()
